"""T26 tests: the worker's maintenance lane — the daily ``evict_expired`` Procrastinate periodic
task (registration + execution) — and the ``build_steps`` shutdown hook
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
