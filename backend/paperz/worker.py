"""Worker entrypoint (``python -m paperz.worker``).

Runs two things until SIGTERM/SIGINT, then exits cleanly **after the current step**:

- the paper-queue :class:`~paperz.queue.dispatcher.Dispatcher` (design §6.7): claims one item
  at a time, heartbeats while it runs, reclaims stale ``running`` items on startup, and on
  shutdown requeues the item it was working on so a restart resumes it from
  ``papers.last_completed_step``;
- a `Procrastinate <https://procrastinate.readthedocs.io>`_ worker on the ``maintenance`` lane
  (queue), concurrency 1, which runs the tasks of :func:`register_maintenance_tasks`: the daily
  ``blob-gc`` job that garbage-collects the blob store (unreferenced blobs at least 24 h old —
  see :mod:`paperz.core.blob_gc`), the daily ``evict-expired-cache`` job that physically deletes
  the expired ``external_cache`` rows (design §6.2, §6.7 "Other work"; the Procrastinate tables
  are created by migration 0005), the ``review-build`` jobs (one manual review-page build per
  button press on the label page, deferred by the API: pages are built only on explicit request,
  there is no periodic review tick) and the **optional periodic PDF re-search** (off by default
  via ``settings['pdf.research']``): when enabled, it re-queues the ``pdf_search`` work of
  ``needs_pdf`` papers whose last search is older than the configured interval, at the lowest
  queue priority. Periodic tasks are deferred by the worker's own periodic deferrer, so they run
  on this lane like any other job. The lane also runs the daily ``remove-old-jobs`` job, which
  defers Procrastinate's builtin ``remove_old_jobs`` (finished jobs older than 7 days — the
  per-minute ``reference-search`` job would otherwise add ~1,440 job rows a day);
- a second Procrastinate worker on the ``references`` lane (queue), concurrency 1, started and
  stopped with the maintenance worker, which runs the periodic ``reference-search`` task of
  :func:`paperz.queue.reference_search.register_reference_search_tasks`: the background title
  search of the raw citation edges the parse step left ``pending`` (follow-up round
  2026-12-14), so it never delays review builds.

The review tasks share the pipeline's LLM client (built once in :func:`run` and passed both to
:func:`~paperz.pipeline.steps.build_steps` and to :func:`register_maintenance_tasks`), so the
provider throttle is shared between the paper queue and review builds, which run one label at a
time. The resources :func:`~paperz.pipeline.steps.build_steps` creates (shared HTTP client,
engine) are closed on shutdown through the returned
:class:`~paperz.pipeline.steps.StepRegistry`'s ``aclose``; the LLM client built here is closed
explicitly.
"""

import asyncio
import logging
import signal
from datetime import UTC, datetime
from uuid import UUID

from procrastinate import App
from procrastinate import retry as procrastinate_retry
from procrastinate.psycopg_connector import PsycopgConnector
from procrastinate.worker import Worker
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.labels import ReviewBuildMode
from paperz.contracts.llm import LlmClient, PromptRepo
from paperz.core.blob_gc import collect_blob_garbage, format_bytes
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import PgCacheRepo, build_pg_repos
from paperz.core.source_usage import PgSourceUsageRecorder
from paperz.llm import PgPromptRepo, build_llm_client
from paperz.parsing import build_grobid_client
from paperz.pipeline.base import Pipeline
from paperz.pipeline.pdf_fetch import PDF_NAMESPACE
from paperz.pipeline.pdf_research import PDF_RESEARCH_TASK, run_periodic_pdf_research
from paperz.pipeline.steps import build_steps
from paperz.pipeline.steps.parse import TEI_NAMESPACE
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.reference_search import register_reference_search_tasks
from paperz.queue.registry import MAINTENANCE_QUEUE, REFERENCES_QUEUE
from paperz.reviews.engine import ReviewEngine
from paperz.reviews.jobs import (
    REVIEW_BUILD_TASK,
    procrastinate_dsn,
)
from paperz.sources import build_sources

# ``procrastinate_dsn`` is re-exported from :mod:`paperz.reviews.jobs`, where it is defined so
# that the review modules never import the worker.
__all__ = [
    "BLOB_GC_CRON",
    "BLOB_GC_TASK",
    "EVICT_EXPIRED_CACHE_CRON",
    "EVICT_EXPIRED_CACHE_TASK",
    "PDF_RESEARCH_CRON",
    "PDF_RESEARCH_TASK",
    "REMOVE_OLD_JOBS_CRON",
    "REMOVE_OLD_JOBS_MAX_HOURS",
    "REMOVE_OLD_JOBS_TASK",
    "build_procrastinate_app",
    "procrastinate_dsn",
    "register_maintenance_tasks",
    "run",
]

logger = logging.getLogger("paperz.worker")


#: Blob-store namespaces the garbage collector manages (the ones ``put`` is called with):
#: PDFs and raw TEI. Passed to the collector so it never touches anything else in the store.
BLOB_GC_NAMESPACES: frozenset[str] = frozenset({PDF_NAMESPACE, TEI_NAMESPACE})

#: Name of the daily blob-store garbage-collection maintenance task (Procrastinate task name).
BLOB_GC_TASK = "blob-gc"

#: Daily at 03:00 UTC — a quiet hour that does not collide with the other maintenance jobs
#: (``evict-expired-cache`` at 04:00, ``pdf_research`` at 05:00). The collector deletes only
#: unreferenced blobs at least 24 h old (:mod:`paperz.core.blob_gc`), so a parse that has
#: written its blob but not yet committed is never touched.
BLOB_GC_CRON = "0 3 * * *"

#: Name of the daily cache-eviction maintenance task (Procrastinate task name).
EVICT_EXPIRED_CACHE_TASK = "evict-expired-cache"

#: Daily at 04:00 UTC — reads never return expired rows (``PgCacheRepo.get`` filters on the
#: indexed ``expires_at``), so physically evicting them once a day is plenty (design §6.2).
EVICT_EXPIRED_CACHE_CRON = "0 4 * * *"

#: Daily at 05:00 UTC: the optional periodic open-access PDF re-search for ``needs_pdf`` papers
#: (``settings['pdf.research']``, **off by default**; a found PDF triggers a parse and a paid
#: analysis). When enabled, papers whose ``pdf_searched_at`` is older than ``interval_days`` (or
#: NULL) are re-queued at the lowest priority, at most ``PDF_RESEARCH_MAX_PER_RUN`` per run.
PDF_RESEARCH_CRON = "0 5 * * *"

#: Name of the daily finished-job cleanup maintenance task (Procrastinate task name).
REMOVE_OLD_JOBS_TASK = "remove-old-jobs"

#: Daily at 06:00 UTC — after the other maintenance jobs. The per-minute ``reference-search`` job
#: adds ~1,440 Procrastinate job rows a day, so finished jobs older than
#: :data:`REMOVE_OLD_JOBS_MAX_HOURS` are removed daily.
REMOVE_OLD_JOBS_CRON = "0 6 * * *"

#: Finished jobs older than this many hours (7 days) are deleted.
REMOVE_OLD_JOBS_MAX_HOURS = 7 * 24


def build_procrastinate_app(settings: Settings) -> App:
    """Procrastinate app connected to the same database (its tables come from migration 0005)."""
    connector = PsycopgConnector(conninfo=procrastinate_dsn(settings.database_url))
    return App(connector=connector)


def register_maintenance_tasks(
    app: App,
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    settings: Settings | None = None,
    llm: LlmClient | None = None,
    prompts: PromptRepo | None = None,
) -> None:
    """Register the maintenance-lane tasks on ``app``.

    ``evict-expired-cache`` runs daily (cron :data:`EVICT_EXPIRED_CACHE_CRON`) on the
    ``maintenance`` queue: it physically deletes the ``external_cache`` rows whose TTL has passed
    (``PgCacheRepo.evict_expired``; reads already ignore them, this reclaims the disk). The
    worker's periodic deferrer schedules it; Procrastinate's unique periodic defer makes sure
    concurrent workers defer it only once per scheduled time.

    ``blob-gc`` runs daily (cron :data:`BLOB_GC_CRON`, 03:00 UTC — a quiet hour that does not
    collide with the other jobs) on the same lane: it garbage-collects the blob store
    (:func:`paperz.core.blob_gc.collect_blob_garbage` with ``apply=True`` and the default
    24 h minimum age) — the re-parse leak (every GROBID run embeds a timestamp, so each parse
    writes a new ``tei`` blob and orphans the previous one). The age guard is what makes this
    safe: a blob written by a parse that has not committed yet is never old enough to be
    deleted, which is why the parse step itself never deletes. The job logs a one-line summary.

    ``review-build`` (review engine, design §6.8) runs one manual review-page build deferred by
    the API (the label page's create/update/rebuild button). It builds a
    :class:`~paperz.reviews.engine.ReviewEngine` over ``sessionmaker`` with the shared LLM client
    (``llm``/``prompts``; built from ``settings`` when not injected, e.g. by tests that call this
    with two arguments). There is deliberately **no periodic review tick** — pages are built
    only on explicit request.

    ``pdf_research`` runs the optional periodic PDF re-search daily (cron
    :data:`PDF_RESEARCH_CRON`; a no-op unless ``settings['pdf.research']`` enables it).
    """
    settings = settings if settings is not None else get_settings()
    if llm is None:
        llm = build_llm_client(settings, sessionmaker)
    if prompts is None:
        prompts = PgPromptRepo(sessionmaker)

    @app.periodic(cron=EVICT_EXPIRED_CACHE_CRON)
    @app.task(queue=MAINTENANCE_QUEUE, name=EVICT_EXPIRED_CACHE_TASK)
    async def evict_expired_cache(timestamp: int) -> int:
        removed = await PgCacheRepo(sessionmaker).evict_expired()
        logger.info(
            "evict_expired_cache: removed %d expired external_cache rows (scheduled at %d)",
            removed,
            timestamp,
        )
        return removed

    # The scheduled timestamp is the run's clock, so tests can drive the task body with a frozen
    # time (no real sleeps). The age guard (default 24 h) is what keeps this safe: a blob written
    # by a parse whose transaction has not committed yet is never old enough to be deleted.
    @app.periodic(cron=BLOB_GC_CRON)
    @app.task(queue=MAINTENANCE_QUEUE, name=BLOB_GC_TASK)
    async def blob_gc(timestamp: int) -> int:
        store = create_blob_store(settings)
        async with sessionmaker() as session:
            report = await collect_blob_garbage(
                session,
                store,
                now=datetime.fromtimestamp(timestamp, tz=UTC),
                apply=True,
                namespaces=BLOB_GC_NAMESPACES,
            )
        logger.info(
            "blob_gc: deleted %d unreferenced blob(s) (%s) across %d namespace(s), min age %s "
            "(scheduled at %d)",
            report.deleted_files,
            format_bytes(report.deleted_bytes),
            len(report.namespaces),
            report.min_age,
            timestamp,
        )
        return report.deleted_files

    @app.task(
        queue=MAINTENANCE_QUEUE,
        name=REVIEW_BUILD_TASK,
        retry=procrastinate_retry.RetryStrategy(max_attempts=3),
    )
    async def review_build(run_id: str, label_id: str, mode: str) -> str:
        engine = ReviewEngine(sessionmaker, llm=llm, prompts=prompts)
        await engine.run_manual_run(UUID(run_id), UUID(label_id), ReviewBuildMode(mode))
        return run_id

    # The scheduled timestamp is the run's clock, so tests can drive the task body with a frozen
    # time (no real sleeps).
    @app.periodic(cron=PDF_RESEARCH_CRON)
    @app.task(queue=MAINTENANCE_QUEUE, name=PDF_RESEARCH_TASK)
    async def pdf_research(timestamp: int) -> int:
        enqueued = await run_periodic_pdf_research(
            sessionmaker, now=datetime.fromtimestamp(timestamp, tz=UTC)
        )
        logger.info(
            "pdf_research: enqueued %d needs_pdf papers for a PDF re-search (scheduled at %d)",
            enqueued,
            timestamp,
        )
        return enqueued

    # Daily cleanup of finished Procrastinate jobs (the per-minute ``reference-search`` job adds
    # ~1,440 job rows a day). The pinned Procrastinate (3.12) ships the builtin
    # ``remove_old_jobs`` task, so this wrapper only defers it onto the maintenance lane with
    # the age cap; the builtin then calls ``job_manager.delete_old_jobs``.
    @app.periodic(cron=REMOVE_OLD_JOBS_CRON)
    @app.task(queue=MAINTENANCE_QUEUE, name=REMOVE_OLD_JOBS_TASK)
    async def remove_old_jobs(timestamp: int) -> int:
        await app.configure_task(
            "procrastinate.builtin_tasks.remove_old_jobs",
            queue=MAINTENANCE_QUEUE,
        ).defer_async(
            max_hours=REMOVE_OLD_JOBS_MAX_HOURS,
            remove_failed=True,
            remove_cancelled=True,
        )
        logger.info(
            "remove_old_jobs: deferred the builtin cleanup of finished jobs older than %d h "
            "(scheduled at %d)",
            REMOVE_OLD_JOBS_MAX_HOURS,
            timestamp,
        )
        return REMOVE_OLD_JOBS_MAX_HOURS


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    # One LLM client shared by the pipeline steps and the review tasks, so the provider
    # throttle covers both (review builds run one label at a time on the maintenance lane).
    llm = build_llm_client(settings, sessionmaker)
    prompts = PgPromptRepo(sessionmaker)
    # One set of source clients (and one shared HTTP client behind them) for the pipeline steps
    # and the reference-search job, so their caches, rate limits and breakers are shared.
    cache_repo, rate_limiter, breaker = build_pg_repos(sessionmaker)
    built_sources = build_sources(
        settings,
        cache=cache_repo,
        rate_limiter=rate_limiter,
        breaker=breaker,
        usage=PgSourceUsageRecorder(sessionmaker),
    )
    clients = {client.name: client for client in built_sources.all_clients()}
    grobid = build_grobid_client(settings)
    steps = build_steps(
        settings=settings,
        sessionmaker=sessionmaker,
        llm=llm,
        prompts=prompts,
        clients=clients,
        pdf_candidates=built_sources.pdf_candidates,
        grobid=grobid,
    )
    pipeline = Pipeline(steps)
    dispatcher = Dispatcher(sessionmaker, pipeline)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    proc_app = build_procrastinate_app(settings)
    register_maintenance_tasks(proc_app, sessionmaker, settings=settings, llm=llm, prompts=prompts)
    register_reference_search_tasks(
        proc_app,
        sessionmaker,
        engine=engine,
        settings=settings,
        clients=clients,
        cache=cache_repo,
    )
    await proc_app.open_async()
    proc_worker = Worker(
        proc_app,
        queues=[MAINTENANCE_QUEUE],
        concurrency=1,
        wait=True,
        install_signal_handlers=False,  # we own the signal handlers
        name="paperz-maintenance",
    )
    ref_worker = Worker(
        proc_app,
        queues=[REFERENCES_QUEUE],
        concurrency=1,
        wait=True,
        install_signal_handlers=False,  # we own the signal handlers
        name="paperz-references",
    )
    proc_task = asyncio.create_task(
        proc_worker.run(),  # type: ignore[no-untyped-call]
        name="procrastinate-worker",
    )
    ref_task = asyncio.create_task(
        ref_worker.run(),  # type: ignore[no-untyped-call]
        name="procrastinate-references-worker",
    )
    disp_task = asyncio.create_task(dispatcher.run(stop), name="paperz-dispatcher")
    logger.info(
        "paperz worker started (queue dispatcher + procrastinate %s and %s lanes)",
        MAINTENANCE_QUEUE,
        REFERENCES_QUEUE,
    )

    try:
        await stop.wait()
    finally:
        logger.info("paperz worker stopping (finishing the current step)")
        # The dispatcher loop checks `stop` between steps: the running item finishes its
        # current step, is requeued, and the loop returns.
        await disp_task
        proc_worker.stop()  # type: ignore[no-untyped-call]
        ref_worker.stop()  # type: ignore[no-untyped-call]
        await proc_task
        await ref_task
        await proc_app.close_async()
        # Close the resources build_steps created (shared HTTP client, its own engine), the LLM
        # client built above (not owned by the registry — it was injected), the source clients'
        # shared HTTP client, and our engine.
        await steps.aclose()
        await llm.aclose()
        grobid_aclose = getattr(grobid, "aclose", None)
        if callable(grobid_aclose):
            await grobid_aclose()
        await built_sources.http_client.aclose()
        await engine.dispose()
        logger.info("paperz worker stopped")


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(run())


if __name__ == "__main__":
    main()
