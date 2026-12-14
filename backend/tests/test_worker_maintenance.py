"""The worker's maintenance lane — the daily ``evict-expired-cache`` Procrastinate periodic task
(registration + execution) — and the ``build_steps`` shutdown hook
(:class:`~paperz.pipeline.steps.StepRegistry`).

The registration/execution tests need the migrated test database (``make test``), so they are
marked ``db``.
"""

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.repos import CachedResponse
from paperz.core.settings import Settings
from paperz.core.source_repos import PgCacheRepo
from paperz.models.ops import ExternalCache
from paperz.pipeline.steps import StepRegistry, build_steps
from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.worker import (
    EVICT_EXPIRED_CACHE_CRON,
    EVICT_EXPIRED_CACHE_TASK,
    register_maintenance_tasks,
)

pytestmark = pytest.mark.db


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker.begin() as session:
        await session.execute(delete(ExternalCache))
    yield sessionmaker
    async with sessionmaker.begin() as session:
        await session.execute(delete(ExternalCache))
    await engine.dispose()


async def test_maintenance_task_is_registered_as_daily_periodic_on_the_maintenance_lane(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, pg)
    # The task exists on the maintenance queue ...
    task = app.tasks[EVICT_EXPIRED_CACHE_TASK]
    assert task.queue == MAINTENANCE_QUEUE
    # ... and is scheduled periodically, daily at 04:00 UTC.
    periodic = app.periodic_registry.periodic_tasks[(EVICT_EXPIRED_CACHE_TASK, "")]
    assert periodic.cron == EVICT_EXPIRED_CACHE_CRON == "0 4 * * *"
    assert periodic.task is task


async def test_evict_expired_cache_task_deletes_only_expired_rows(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    cache = PgCacheRepo(pg)
    await cache.set(
        "expired-1",
        CachedResponse(status=200, body="{}", content_type="application/json", fetched_at=now),
        ttl_s=-10.0,
    )
    await cache.set(
        "expired-2",
        CachedResponse(status=200, body="{}", content_type="application/json", fetched_at=now),
        ttl_s=-1.0,
    )
    await cache.set(
        "live",
        CachedResponse(status=200, body="{}", content_type="application/json", fetched_at=now),
        ttl_s=3600.0,
    )

    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, pg)
    task = app.tasks[EVICT_EXPIRED_CACHE_TASK]
    # Calling the task runs the job function directly (Procrastinate passes `timestamp`).
    removed = await task(timestamp=1_800_000_000)
    assert removed == 2
    assert await cache.get("live") is not None
    async with pg.begin() as session:
        keys = (await session.execute(select(ExternalCache.key))).scalars().all()
    assert keys == ["live"]


# --- build_steps shutdown hook -----------------------------------------------------------


async def test_build_steps_registry_closes_the_http_client_it_created(
    pg: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    registry = build_steps(settings=settings, sessionmaker=pg)
    assert isinstance(registry, StepRegistry)
    assert set(registry)  # the steps are all there
    client = registry._http_client
    assert client is not None and not client.is_closed
    await registry.aclose()
    assert client.is_closed
    # Idempotent.
    await registry.aclose()


async def test_build_steps_does_not_close_injected_collaborators(
    pg: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    from paperz.contracts.domain import SourceName
    from paperz.contracts.fakes import (
        FakePdfCandidateProvider,
        FakeSourceClient,
        InMemoryBlobStore,
    )

    clients = {SourceName.S2: FakeSourceClient(SourceName.S2)}
    registry = build_steps(
        settings=settings,
        sessionmaker=pg,
        clients=clients,
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
    )
    # Everything was injected: the registry owns nothing and closes nothing.
    assert registry._http_client is None
    assert registry._engine is None
    await registry.aclose()  # no-op, must not raise


# --- the reference-search lane (R1) --------------------------------------------------------


async def test_reference_search_task_is_registered_as_minutely_periodic_on_its_own_lane(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    from procrastinate.testing import InMemoryConnector

    from paperz.queue.reference_search import (
        REFERENCE_SEARCH_CRON,
        REFERENCE_SEARCH_TASK,
        register_reference_search_tasks,
    )
    from paperz.queue.registry import REFERENCES_QUEUE

    app = App(connector=InMemoryConnector())
    register_reference_search_tasks(app, pg)
    task = app.tasks[REFERENCE_SEARCH_TASK]
    assert task.queue == REFERENCES_QUEUE
    assert REFERENCES_QUEUE != "maintenance"
    periodic = app.periodic_registry.periodic_tasks[(REFERENCE_SEARCH_TASK, "")]
    assert periodic.cron == REFERENCE_SEARCH_CRON == "* * * * *"
    assert periodic.task is task


async def test_remove_old_jobs_task_is_registered_daily_and_defers_the_builtin(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    from procrastinate.testing import InMemoryConnector

    from paperz.queue.registry import MAINTENANCE_QUEUE
    from paperz.worker import (
        REMOVE_OLD_JOBS_CRON,
        REMOVE_OLD_JOBS_MAX_HOURS,
        REMOVE_OLD_JOBS_TASK,
    )

    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(app, pg)
    task = app.tasks[REMOVE_OLD_JOBS_TASK]
    assert task.queue == MAINTENANCE_QUEUE
    periodic = app.periodic_registry.periodic_tasks[(REMOVE_OLD_JOBS_TASK, "")]
    assert periodic.cron == REMOVE_OLD_JOBS_CRON == "0 6 * * *"
    assert REMOVE_OLD_JOBS_MAX_HOURS == 7 * 24

    # Running the task defers Procrastinate's builtin remove_old_jobs on the maintenance lane
    # with the 7-day cap.
    connector = app.connector
    assert isinstance(connector, InMemoryConnector)
    await task(timestamp=1_800_000_000)
    jobs = list(connector.jobs.values())
    assert len(jobs) == 1
    job = jobs[0]
    assert job["task_name"].endswith("remove_old_jobs")
    assert job["queue_name"] == MAINTENANCE_QUEUE
    assert job["args"] == {
        "max_hours": REMOVE_OLD_JOBS_MAX_HOURS,
        "remove_failed": True,
        "remove_cancelled": True,
    }


async def test_delete_old_jobs_removes_finished_jobs_older_than_the_cap(
    pg: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    """The builtin cleanup's effect on the real Procrastinate schema: a finished job whose latest
    event is older than the cap is deleted; a recent finished job and an open one stay."""
    from datetime import UTC, datetime, timedelta

    import psycopg

    from paperz.reviews.jobs import procrastinate_dsn
    from paperz.worker import REMOVE_OLD_JOBS_MAX_HOURS, build_procrastinate_app

    dsn = procrastinate_dsn(settings.database_url)
    now = datetime.now(UTC)
    old = now - timedelta(hours=REMOVE_OLD_JOBS_MAX_HOURS + 24)
    recent = now - timedelta(hours=1)

    async def insert_job(status: str, event_at: datetime | None) -> int:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            cursor = await conn.execute(
                "INSERT INTO procrastinate_jobs (queue_name, task_name, status) "
                "VALUES ('references', 'reference-search', %s) RETURNING id",
                (status,),
            )
            row = await cursor.fetchone()
            assert row is not None
            new_job_id = int(row[0])
            if event_at is not None:
                await conn.execute(
                    "INSERT INTO procrastinate_events (job_id, type, at) "
                    "VALUES (%s, 'deferred', %s)",
                    (new_job_id, event_at),
                )
                if status != "todo":
                    await conn.execute(
                        "INSERT INTO procrastinate_events (job_id, type, at) "
                        "VALUES (%s, 'succeeded', %s)",
                        (new_job_id, event_at),
                    )
            return new_job_id

    inserted: list[int] = []
    try:
        inserted.append(await insert_job("succeeded", old))  # old finished job: deleted
        inserted.append(await insert_job("succeeded", recent))  # recent finished job: kept
        inserted.append(await insert_job("todo", recent))  # open job: kept
        app = build_procrastinate_app(settings)
        await app.open_async()
        try:
            await app.job_manager.delete_old_jobs(
                nb_hours=REMOVE_OLD_JOBS_MAX_HOURS, include_failed=True, include_cancelled=True
            )
        finally:
            await app.close_async()
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            rows = await conn.execute(
                "SELECT id, status FROM procrastinate_jobs WHERE id = ANY(%s)",
                (inserted,),
            )
            remaining = {row[0]: row[1] async for row in rows}
        # only the old finished job was removed; the recent finished one and the open one stay
        assert remaining == {inserted[1]: "succeeded", inserted[2]: "todo"}
    finally:
        async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
            await conn.execute(
                "DELETE FROM procrastinate_events WHERE job_id = ANY(%s)", (inserted,)
            )
            await conn.execute("DELETE FROM procrastinate_jobs WHERE id = ANY(%s)", (inserted,))
