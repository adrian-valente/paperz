"""T26 tests: the Postgres AIMD rate bucket (``PgRateLimitRepo.adjust_rate`` / ``acquire`` with
``current_rate``) and migration 0009 (the ``external_cache.expires_at`` index and the
``rate_limit_buckets.current_rate`` column).

These need the worktree's migrated test database (``make test`` sets ``PAPERZ_DATABASE_URL``), so
they are marked ``db``. Like ``test_source_repos.py``, they use a real sessionmaker with committed
transactions and clean the ops tables around each test.
"""

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.core.ratelimit import aimd_floor, aimd_increase_step
from paperz.core.source_repos import PgCacheRepo, PgRateLimitRepo
from paperz.models.ops import ExternalCache, RateLimitBucket

pytestmark = pytest.mark.db


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A real sessionmaker to the test database plus cleanup of the ops tables around each test."""
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker.begin() as session:
        await session.execute(delete(RateLimitBucket))
        await session.execute(delete(ExternalCache))
    yield sessionmaker
    async with sessionmaker.begin() as session:
        await session.execute(delete(RateLimitBucket))
        await session.execute(delete(ExternalCache))
    await engine.dispose()


async def _bucket(pg: async_sessionmaker[AsyncSession], source: SourceName) -> RateLimitBucket:
    async with pg.begin() as session:
        return (
            await session.execute(select(RateLimitBucket).where(RateLimitBucket.source == source))
        ).scalar_one()


async def _set_updated_at(
    pg: async_sessionmaker[AsyncSession], source: SourceName, seconds_ago: float
) -> None:
    """Move the bucket's ``updated_at`` back, simulating elapsed time (the repo reads the DB
    clock)."""
    async with pg.begin() as session:
        await session.execute(
            update(RateLimitBucket)
            .where(RateLimitBucket.source == source)
            .values(updated_at=text(f"now() - interval '{seconds_ago} seconds'"))
        )


# --- AIMD: adjust_rate ---------------------------------------------------------------


async def test_adjust_rate_throttled_halves_down_to_the_floor(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgRateLimitRepo(pg)
    max_rate = 0.8  # RATE_LIMITS[S2]
    floor = aimd_floor(max_rate)
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=True
    ) == pytest.approx(0.4)
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=True
    ) == pytest.approx(0.2)
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=True
    ) == pytest.approx(0.1)
    # 0.05 would be below the floor: clamped.
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=True
    ) == pytest.approx(floor)
    assert (await _bucket(pg, SourceName.S2)).current_rate == pytest.approx(floor)


async def test_adjust_rate_success_adds_a_step_up_to_the_max(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgRateLimitRepo(pg)
    max_rate = 0.8
    step = aimd_increase_step(max_rate)
    # NULL current_rate means "the configured max": a success cannot go above it.
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=False
    ) == pytest.approx(max_rate)
    await repo.adjust_rate(SourceName.S2, max_rate_per_s=max_rate, throttled=True)
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=True
    ) == pytest.approx(0.2)
    assert await repo.adjust_rate(
        SourceName.S2, max_rate_per_s=max_rate, throttled=False
    ) == pytest.approx(0.2 + step)
    # Climb back to the ceiling: never above max_rate.
    rate = 0.2 + step
    for _ in range(50):
        rate = await repo.adjust_rate(SourceName.S2, max_rate_per_s=max_rate, throttled=False)
    assert rate == pytest.approx(max_rate)


async def test_adjust_rate_is_shared_between_repo_instances(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """Two processes (two repo instances over the same DB) converge on one rate."""
    repo_a = PgRateLimitRepo(pg)
    repo_b = PgRateLimitRepo(pg)
    assert await repo_a.adjust_rate(
        SourceName.S2, max_rate_per_s=0.8, throttled=True
    ) == pytest.approx(0.4)
    # The other process sees the halved rate as its base for the next decrease.
    assert await repo_b.adjust_rate(
        SourceName.S2, max_rate_per_s=0.8, throttled=True
    ) == pytest.approx(0.2)


async def test_acquire_refills_with_the_stored_current_rate(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgRateLimitRepo(pg)
    max_rate = 0.8
    # Take the single burst token.
    assert await repo.acquire(SourceName.S2, max_rate, burst=1) == 0.0
    # Halve the rate down to the floor (0.1 req/s) and let 5 s pass.
    for _ in range(10):
        await repo.adjust_rate(SourceName.S2, max_rate_per_s=max_rate, throttled=True)
    await _set_updated_at(pg, SourceName.S2, 5.0)
    # Refill = 5 s * 0.1 = 0.5 tokens < 1 -> wait (1 - 0.5) / 0.1 = 5 s. With the configured
    # max (0.8) the bucket would have refilled to the burst cap and granted the token.
    wait = await repo.acquire(SourceName.S2, max_rate, burst=1)
    # Elapsed time after the backdating only lowers the wait (see the test below).
    assert 4.5 < wait <= 5.0 + 0.2


async def test_acquire_clamps_a_stored_rate_above_the_configured_max(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgRateLimitRepo(pg)
    max_rate = 0.8
    async with pg.begin() as session:
        await session.execute(
            update(RateLimitBucket)
            .where(RateLimitBucket.source == SourceName.S2)
            .values(current_rate=100.0)
        )
    # A stale/high stored rate is clamped to the configured max on acquire (license §5.1) and
    # persisted back.
    assert await repo.acquire(SourceName.S2, max_rate, burst=1) == 0.0
    assert (await _bucket(pg, SourceName.S2)).current_rate == pytest.approx(max_rate)


async def test_acquire_without_stored_rate_uses_the_configured_rate(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgRateLimitRepo(pg)
    assert await repo.acquire(SourceName.S2, 0.8, burst=1) == 0.0
    await _set_updated_at(pg, SourceName.S2, 0.5)
    # 0.5 s * 0.8 = 0.4 tokens -> wait (1 - 0.4) / 0.8 = 0.75 s. Time spent between the backdating
    # and the acquire only refills the bucket further, so the wait can only come out lower (slow
    # CI runners); a wrong rate would land far outside the bounds (0.1/s: 9.5 s, 1.6/s: 0.125 s).
    wait = await repo.acquire(SourceName.S2, 0.8, burst=1)
    assert 0.5 < wait <= 0.75 + 0.05


# --- migration 0009 --------------------------------------------------------------------


async def test_migration_0009_added_the_expires_at_index_and_current_rate_column(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    async with pg.begin() as session:
        indexes = (
            (
                await session.execute(
                    text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE tablename = 'external_cache' "
                        "AND indexname = 'ix_external_cache_expires_at'"
                    )
                )
            )
            .scalars()
            .all()
        )
        columns = (
            await session.execute(
                text(
                    "SELECT column_name, is_nullable FROM information_schema.columns "
                    "WHERE table_name = 'rate_limit_buckets' AND column_name = 'current_rate'"
                )
            )
        ).all()
    assert indexes == ["ix_external_cache_expires_at"]
    assert columns == [("current_rate", "YES")]


async def test_evict_expired_uses_the_indexed_column(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """The daily maintenance job's delete: expired rows go, live rows stay."""
    from paperz.contracts.repos import CachedResponse

    now = datetime.now(UTC)
    cache = PgCacheRepo(pg)
    await cache.set(
        "expired",
        CachedResponse(status=200, body="{}", content_type="application/json", fetched_at=now),
        ttl_s=-1.0,  # already expired
    )
    await cache.set(
        "live",
        CachedResponse(status=200, body="{}", content_type="application/json", fetched_at=now),
        ttl_s=3600.0,
    )
    assert await cache.get("expired") is None
    removed = await cache.evict_expired()
    assert removed == 1
    assert await cache.get("live") is not None
    async with pg.begin() as session:
        remaining = (
            (await session.execute(select(ExternalCache.key).where(ExternalCache.key == "live")))
            .scalars()
            .all()
        )
    assert remaining == ["live"]
