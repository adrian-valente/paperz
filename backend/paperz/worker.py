"""Worker entrypoint (``python -m paperz.worker``).

Runs two things until SIGTERM/SIGINT, then exits cleanly **after the current step**:

- the paper-queue :class:`~paperz.queue.dispatcher.Dispatcher` (design §6.7): claims one item
  at a time, heartbeats while it runs, reclaims stale ``running`` items on startup, and on
  shutdown requeues the item it was working on so a restart resumes it from
  ``papers.last_completed_step``;
- a `Procrastinate <https://procrastinate.readthedocs.io>`_ worker on the ``maintenance`` lane
  (queue), concurrency 1, which runs the registered maintenance tasks — currently
  :func:`register_maintenance_tasks`'s daily ``evict_expired`` job that physically deletes the
  expired ``external_cache`` rows (design §6.2, §6.7 "Other work"; its tables are created by
  migration ``0005_T6_procrastinate``), the periodic ``review-schedule-tick`` (every 15 minutes;
  starts the nightly review build when due — T34, design §6.8) and the deferred ``review-build``
  jobs (manual "rebuild now", deferred by the API). Periodic tasks are deferred by the worker's
  own periodic deferrer, so they run on this lane like any other job.

The review tasks share the pipeline's LLM client (built once in :func:`run` and passed both to
:func:`~paperz.pipeline.steps.build_steps` and to :func:`register_maintenance_tasks`), so the
provider throttle is shared between the paper queue and review builds, which run one label at a
time. Steps are injected: :func:`paperz.pipeline.steps.build_steps` builds them (T7's real steps),
and the resources it creates (shared HTTP client, engine) are closed on shutdown through the
returned :class:`~paperz.pipeline.steps.StepRegistry`'s ``aclose`` (T26); the LLM client built
here is closed the same way.
"""

import asyncio
import logging
import signal
from uuid import UUID

from procrastinate import App
from procrastinate import retry as procrastinate_retry
from procrastinate.psycopg_connector import PsycopgConnector
from procrastinate.worker import Worker
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.labels import ReviewBuildMode
from paperz.contracts.llm import LlmClient, PromptRepo
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import PgCacheRepo
from paperz.llm import PgPromptRepo, build_llm_client
from paperz.pipeline.base import Pipeline
from paperz.pipeline.steps import build_steps
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.reviews.engine import ReviewEngine
from paperz.reviews.jobs import (
    REVIEW_BUILD_TASK,
    REVIEW_SCHEDULE_TICK_TASK,
    REVIEW_TICK_CRON,
    procrastinate_dsn,
)

# ``procrastinate_dsn`` is re-exported here for the existing worker tests
# (``tests/test_queue_worker.py`` imports it from ``paperz.worker``); the canonical definition
# lives in :mod:`paperz.reviews.jobs` so the review modules never import the worker.
__all__ = [
    "EVICT_EXPIRED_CACHE_CRON",
    "EVICT_EXPIRED_CACHE_TASK",
    "build_procrastinate_app",
    "procrastinate_dsn",
    "register_maintenance_tasks",
    "run",
]

logger = logging.getLogger("paperz.worker")


#: Name of the daily cache-eviction maintenance task (Procrastinate task name).
EVICT_EXPIRED_CACHE_TASK = "evict-expired-cache"

#: Daily at 04:00 UTC — reads never return expired rows (``PgCacheRepo.get`` filters on
#: ``expires_at``, now indexed), so physically evicting them once a day is plenty (design §6.2).
EVICT_EXPIRED_CACHE_CRON = "0 4 * * *"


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
    """Register the maintenance-lane tasks on ``app`` (T26, T34).

    ``evict_expired`` runs daily (cron :data:`EVICT_EXPIRED_CACHE_CRON`) on the ``maintenance``
    queue: it physically deletes the ``external_cache`` rows whose TTL has passed
    (``PgCacheRepo.evict_expired``; reads already ignore them, this reclaims the disk). The
    worker's periodic deferrer schedules it; Procrastinate's unique periodic defer makes sure
    concurrent workers defer it only once per scheduled time.

    T34 (review engine, design §6.8): ``review-schedule-tick`` runs every
    :data:`~paperz.reviews.jobs.REVIEW_TICK_CRON` and starts the nightly review build when the
    ``reviews.schedule`` setting says it is due (once per local day, guarded in the database), and
    ``review-build`` runs one manual "rebuild now" job deferred by the API. Both build a
    :class:`~paperz.reviews.engine.ReviewEngine` over ``sessionmaker`` with the shared LLM client
    (``llm``/``prompts``; built from ``settings`` when not injected, e.g. by the T26 tests that call
    this with two arguments).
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

    @app.periodic(cron=REVIEW_TICK_CRON)
    @app.task(
        queue=MAINTENANCE_QUEUE,
        name=REVIEW_SCHEDULE_TICK_TASK,
        retry=procrastinate_retry.RetryStrategy(max_attempts=3),
    )
    async def review_schedule_tick(timestamp: int) -> str | None:
        engine = ReviewEngine(sessionmaker, llm=llm, prompts=prompts)
        run_id = await engine.maybe_start_nightly()
        if run_id is not None:
            logger.info("review schedule tick: started nightly review run %s", run_id)
        return str(run_id) if run_id is not None else None

    @app.task(
        queue=MAINTENANCE_QUEUE,
        name=REVIEW_BUILD_TASK,
        retry=procrastinate_retry.RetryStrategy(max_attempts=3),
    )
    async def review_build(run_id: str, label_id: str, mode: str) -> str:
        engine = ReviewEngine(sessionmaker, llm=llm, prompts=prompts)
        await engine.run_manual_run(UUID(run_id), UUID(label_id), ReviewBuildMode(mode))
        return run_id


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    # One LLM client shared by the pipeline steps and the review tasks, so the provider
    # throttle covers both (review builds run one label at a time on the maintenance lane).
    llm = build_llm_client(settings, sessionmaker)
    prompts = PgPromptRepo(sessionmaker)
    steps = build_steps(settings=settings, sessionmaker=sessionmaker, llm=llm, prompts=prompts)
    pipeline = Pipeline(steps)
    dispatcher = Dispatcher(sessionmaker, pipeline)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    proc_app = build_procrastinate_app(settings)
    register_maintenance_tasks(proc_app, sessionmaker, settings=settings, llm=llm, prompts=prompts)
    await proc_app.open_async()
    proc_worker = Worker(
        proc_app,
        queues=[MAINTENANCE_QUEUE],
        concurrency=1,
        wait=True,
        install_signal_handlers=False,  # we own the signal handlers
        name="paperz-maintenance",
    )
    proc_task = asyncio.create_task(
        proc_worker.run(),  # type: ignore[no-untyped-call]
        name="procrastinate-worker",
    )
    disp_task = asyncio.create_task(dispatcher.run(stop), name="paperz-dispatcher")
    logger.info(
        "paperz worker started (queue dispatcher + procrastinate %s lane)", MAINTENANCE_QUEUE
    )

    try:
        await stop.wait()
    finally:
        logger.info("paperz worker stopping (finishing the current step)")
        # The dispatcher loop checks `stop` between steps: the running item finishes its
        # current step, is requeued, and the loop returns.
        await disp_task
        proc_worker.stop()  # type: ignore[no-untyped-call]
        await proc_task
        await proc_app.close_async()
        # Close the resources build_steps created (shared HTTP client, its own engine), the LLM
        # client built above (not owned by the registry — it was injected), and our engine.
        await steps.aclose()
        await llm.aclose()
        await engine.dispose()
        logger.info("paperz worker stopped")


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(run())


if __name__ == "__main__":
    main()
