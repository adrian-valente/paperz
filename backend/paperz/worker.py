"""Worker entrypoint (``python -m paperz.worker``).

Runs two things until SIGTERM/SIGINT, then exits cleanly **after the current step**:

- the paper-queue :class:`~paperz.queue.dispatcher.Dispatcher` (design §6.7): claims one item
  at a time, heartbeats while it runs, reclaims stale ``running`` items on startup, and on
  shutdown requeues the item it was working on so a restart resumes it from
  ``papers.last_completed_step``;
- a `Procrastinate <https://procrastinate.readthedocs.io>`_ worker on the ``maintenance`` lane
  (queue), concurrency 1, with no tasks yet — sprint 2 adds review-page rebuilds, re-embedding
  and other background work there (design §6.7 "Other work"). Its tables are created by
  migration ``0005_T6_procrastinate``.

Steps are injected: :func:`paperz.queue.registry.build_default_steps` uses T7's real steps from
``paperz.pipeline.steps`` once they land, and no-op steps until then.
"""

import asyncio
import logging
import signal

from procrastinate import App
from procrastinate.psycopg_connector import PsycopgConnector
from procrastinate.worker import Worker
from psycopg import conninfo as psycopg_conninfo

from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.registry import MAINTENANCE_QUEUE, build_default_steps

logger = logging.getLogger("paperz.worker")


#: Postgres schema holding Procrastinate's own tables (migration 0005). Its bundled SQL uses
#: unqualified names, so every Procrastinate connection must run with this search_path.
PROCRASTINATE_SCHEMA = "procrastinate"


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


async def run() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)

    pipeline = Pipeline(build_default_steps())
    dispatcher = Dispatcher(sessionmaker, pipeline)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    proc_app = build_procrastinate_app(settings)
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
        await engine.dispose()
        logger.info("paperz worker stopped")


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    asyncio.run(run())


if __name__ == "__main__":
    main()
