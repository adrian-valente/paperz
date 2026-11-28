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
  migration ``0005_T6_procrastinate``). Periodic tasks are deferred by the worker's own
  periodic deferrer, so they run on this lane like any other job.

Steps are injected: :func:`paperz.pipeline.steps.build_steps` builds them (T7's real steps), and
the resources it creates (shared HTTP client, engine) are closed on shutdown through the
returned :class:`~paperz.pipeline.steps.StepRegistry`'s ``aclose`` (T26).
"""

import asyncio
import logging
import signal

from procrastinate import App
from procrastinate.psycopg_connector import PsycopgConnector
from procrastinate.worker import Worker
from psycopg import conninfo as psycopg_conninfo
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import PgCacheRepo
from paperz.pipeline.base import Pipeline
from paperz.pipeline.steps import build_steps
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.registry import MAINTENANCE_QUEUE

logger = logging.getLogger("paperz.worker")


#: Postgres schema holding Procrastinate's own tables (migration 0005). Its bundled SQL uses
#: unqualified names, so every Procrastinate connection must run with this search_path.
PROCRASTINATE_SCHEMA = "procrastinate"

#: Name of the daily cache-eviction maintenance task (Procrastinate task name).
EVICT_EXPIRED_CACHE_TASK = "evict-expired-cache"

#: Daily at 04:00 UTC — reads never return expired rows (``PgCacheRepo.get`` filters on
#: ``expires_at``, now indexed), so physically evicting them once a day is plenty (design §6.2).
EVICT_EXPIRED_CACHE_CRON = "0 4 * * *"


def procrastinate_dsn(database_url: str) -> str:
    """The Procrastinate connector speaks psycopg, not asyncpg: same database, plain DSN, plus
    the search_path pointing at Procrastinate's own schema (see migration 0005)."""
    if database_url.startswith("postgresql+asyncpg://"):
        database_url = "postgresql://" + database_url[len("postgresql+asyncpg://") :]
    return psycopg_conninfo.make_conninfo(
        database_url, options=f"-csearch_path={PROCRASTINATE_SCHEMA},public"
    )


def build_procrastinate_app(settings: Settings) -> App:
    """Procrastinate app connected to the same database (its tables come from migration 0005)."""
    connector = PsycopgConnector(conninfo=procrastinate_dsn(settings.database_url))
    return App(connector=connector)


def register_maintenance_tasks(app: App, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    """Register the maintenance-lane tasks on ``app`` (T26).

    ``evict_expired`` runs daily (cron :data:`EVICT_EXPIRED_CACHE_CRON`) on the ``maintenance``
    queue: it physically deletes the ``external_cache`` rows whose TTL has passed
    (``PgCacheRepo.evict_expired``; reads already ignore them, this reclaims the disk). The
    worker's periodic deferrer schedules it; Procrastinate's unique periodic defer makes sure
    concurrent workers defer it only once per scheduled time.
    """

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


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    steps = build_steps(settings=settings, sessionmaker=sessionmaker)
    pipeline = Pipeline(steps)
    dispatcher = Dispatcher(sessionmaker, pipeline)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    proc_app = build_procrastinate_app(settings)
    register_maintenance_tasks(proc_app, sessionmaker)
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
        # Close the resources build_steps created (shared HTTP client, its own engine).
        await steps.aclose()
        await engine.dispose()
        logger.info("paperz worker stopped")


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(run())


if __name__ == "__main__":
    main()
