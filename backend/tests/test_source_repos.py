"""Unit tests for the Postgres-backed repos in ``paperz.core.source_repos`` (T3b).

These tests need the worktree's migrated test database (``make test`` sets
``PAPERZ_DATABASE_URL``), so they are marked ``db``. They cannot use the rolled-back
``db_session`` fixture — the repos run their own committed transactions — so a fixture here
creates a real engine/sessionmaker and deletes every row of the three ops tables before and
after each test.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CachedResponse, CacheRepo, CircuitBreakerRepo, RateLimitRepo
from paperz.core.source_repos import (
    PgCacheRepo,
    PgCircuitBreakerRepo,
    PgRateLimitRepo,
    build_pg_repos,
)
from paperz.models.ops import ExternalCache, RateLimitBucket
from paperz.models.source_breakers import SourceBreaker

pytestmark = pytest.mark.db


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


async def _clean_ops_tables(session: AsyncSession) -> None:
    await session.execute(delete(SourceBreaker))
    await session.execute(delete(RateLimitBucket))
    await session.execute(delete(ExternalCache))


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A real sessionmaker to the test database plus cleanup of the ops tables around each test."""
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker.begin() as session:
        await _clean_ops_tables(session)
    yield sessionmaker
    async with sessionmaker.begin() as session:
        await _clean_ops_tables(session)
    await engine.dispose()


def _response(body: str = "{}", status: int = 200) -> CachedResponse:
    return CachedResponse(
        status=status, body=body, content_type="application/json", fetched_at=datetime.now(UTC)
    )


# --- PgCacheRepo ---------------------------------------------------------------


async def test_cache_set_then_get_roundtrips(pg: async_sessionmaker[AsyncSession]) -> None:
    cache: CacheRepo = PgCacheRepo(pg)  # protocol conformance is checked by mypy
    response = _response(body='{"ok": true}')
    await cache.set("k1", response, ttl_s=60.0)
    assert await cache.get("k1") == response


async def test_cache_get_missing_key_returns_none(pg: async_sessionmaker[AsyncSession]) -> None:
    cache = PgCacheRepo(pg)
    assert await cache.get("nope") is None


async def test_cache_expired_rows_are_not_returned(pg: async_sessionmaker[AsyncSession]) -> None:
    cache = PgCacheRepo(pg)
    await cache.set("stale", _response(), ttl_s=-1.0)  # already expired
    await cache.set("fresh", _response(), ttl_s=60.0)
    assert await cache.get("stale") is None
    assert await cache.get("fresh") is not None


async def test_cache_set_overwrites_existing_key(pg: async_sessionmaker[AsyncSession]) -> None:
    cache = PgCacheRepo(pg)
    await cache.set("k", _response(body="old"), ttl_s=60.0)
    await cache.set("k", _response(body="new", status=201), ttl_s=60.0)
    got = await cache.get("k")
    assert got is not None
    assert (got.status, got.body) == (201, "new")


async def test_cache_keys_are_independent(pg: async_sessionmaker[AsyncSession]) -> None:
    cache = PgCacheRepo(pg)
    await cache.set("a", _response(body="A"), ttl_s=60.0)
    await cache.set("b", _response(body="B"), ttl_s=60.0)
    got_a, got_b = await cache.get("a"), await cache.get("b")
    assert got_a is not None and got_a.body == "A"
    assert got_b is not None and got_b.body == "B"


async def test_cache_evict_expired_removes_only_expired_rows(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    cache = PgCacheRepo(pg)
    await cache.set("keep", _response(), ttl_s=3600.0)
    await cache.set("drop1", _response(), ttl_s=-2.0)
    await cache.set("drop2", _response(), ttl_s=-1.0)
    assert await cache.evict_expired() == 2
    assert await cache.get("keep") is not None
    assert await cache.get("drop1") is None
    assert await cache.evict_expired() == 0  # nothing left to evict


async def test_cache_content_type_none_roundtrips(pg: async_sessionmaker[AsyncSession]) -> None:
    cache = PgCacheRepo(pg)
    response = CachedResponse(status=204, body="", content_type=None, fetched_at=datetime.now(UTC))
    await cache.set("k", response, ttl_s=60.0)
    assert await cache.get("k") == response


# --- PgRateLimitRepo -----------------------------------------------------------


async def test_rate_limit_burst_is_granted_then_wait(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    limiter: RateLimitRepo = PgRateLimitRepo(pg)  # protocol conformance checked by mypy
    source = SourceName.S2
    # 0.2 tokens/s: a refilled token is 5 s away, so nothing refills during this test.
    assert await limiter.acquire(source, rate_per_s=0.2, burst=3) == 0.0
    assert await limiter.acquire(source, rate_per_s=0.2, burst=3) == 0.0
    assert await limiter.acquire(source, rate_per_s=0.2, burst=3) == 0.0
    wait_s = await limiter.acquire(source, rate_per_s=0.2, burst=3)
    assert 0.0 < wait_s <= 5.0  # one token at 0.2/s is at most five seconds away


async def test_rate_limit_refills_over_time(pg: async_sessionmaker[AsyncSession]) -> None:
    limiter = PgRateLimitRepo(pg)
    source = SourceName.CROSSREF
    rate = 5.0  # one token every 200 ms, so a grant needs >= 200 ms of elapsed time
    assert await limiter.acquire(source, rate_per_s=rate, burst=1) == 0.0

    async def backdate(interval: str) -> None:
        async with pg.begin() as session:
            await session.execute(
                update(RateLimitBucket)
                .where(RateLimitBucket.source == source)
                .values(updated_at=text(f"now() - interval '{interval}'"))
            )

    # 100 ms elapsed at 5 tokens/s refills half a token: not enough, so the call must wait.
    await backdate("100 milliseconds")
    wait_s = await limiter.acquire(source, rate_per_s=rate, burst=1)
    assert 0.0 < wait_s <= 0.1  # (1 - 0.5) / 5 = 100 ms; more elapsed time only shrinks the wait
    # A full second refills a whole token (capped at burst): granted immediately again.
    await backdate("1 second")
    assert await limiter.acquire(source, rate_per_s=rate, burst=1) == 0.0


async def test_rate_limit_refill_is_capped_at_burst(pg: async_sessionmaker[AsyncSession]) -> None:
    limiter = PgRateLimitRepo(pg)
    source = SourceName.ARXIV
    rate = 0.2
    assert await limiter.acquire(source, rate_per_s=rate, burst=2) == 0.0
    assert await limiter.acquire(source, rate_per_s=rate, burst=2) == 0.0
    assert (await limiter.acquire(source, rate_per_s=rate, burst=2)) > 0.0
    # Pretend 100 s passed: the bucket may hold at most `burst` tokens, not burst + 100*rate.
    async with pg.begin() as session:
        await session.execute(
            update(RateLimitBucket)
            .where(RateLimitBucket.source == source)
            .values(updated_at=text("now() - interval '100 seconds'"))
        )
    assert await limiter.acquire(source, rate_per_s=rate, burst=2) == 0.0
    assert await limiter.acquire(source, rate_per_s=rate, burst=2) == 0.0
    assert (await limiter.acquire(source, rate_per_s=rate, burst=2)) > 0.0


async def test_rate_limit_concurrent_acquires_spend_each_token_once(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    limiter = PgRateLimitRepo(pg)
    source = SourceName.BIORXIV
    # burst=1 and a near-zero rate: exactly one of the racing acquires may get the token.
    results = await asyncio.gather(
        *[limiter.acquire(source, rate_per_s=1e-9, burst=1) for _ in range(8)]
    )
    assert results.count(0.0) == 1
    assert all(wait_s > 0.0 for wait_s in results if wait_s != 0.0)


async def test_rate_limit_buckets_are_per_source(pg: async_sessionmaker[AsyncSession]) -> None:
    limiter = PgRateLimitRepo(pg)
    assert await limiter.acquire(SourceName.S2, rate_per_s=0.2, burst=1) == 0.0
    assert (await limiter.acquire(SourceName.S2, rate_per_s=0.2, burst=1)) > 0.0
    # A different source has its own, still-full bucket.
    assert await limiter.acquire(SourceName.PUBMED, rate_per_s=0.2, burst=1) == 0.0


async def test_rate_limit_rejects_non_positive_rate(pg: async_sessionmaker[AsyncSession]) -> None:
    limiter = PgRateLimitRepo(pg)
    with pytest.raises(ValueError):
        await limiter.acquire(SourceName.S2, rate_per_s=0.0, burst=1)


# --- PgCircuitBreakerRepo --------------------------------------------------------


async def test_breaker_record_failure_counts_consecutive_failures(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    breaker: CircuitBreakerRepo = PgCircuitBreakerRepo(pg)  # protocol conformance via mypy
    source = SourceName.S2
    assert await breaker.record_failure(source) == 1
    assert await breaker.record_failure(source) == 2
    assert await breaker.record_failure(source) == 3


async def test_breaker_record_success_resets_counter_and_closes(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    breaker = PgCircuitBreakerRepo(pg)
    source = SourceName.UNPAYWALL
    await breaker.record_failure(source)
    await breaker.record_failure(source)
    await breaker.trip(source, datetime.now(UTC) + timedelta(hours=1))
    await breaker.record_success(source)
    assert await breaker.open_until(source) is None
    assert await breaker.record_failure(source) == 1


async def test_breaker_open_until_none_when_never_tripped(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    breaker = PgCircuitBreakerRepo(pg)
    assert await breaker.open_until(SourceName.CROSSREF) is None


async def test_breaker_trip_is_visible_and_expires(pg: async_sessionmaker[AsyncSession]) -> None:
    breaker = PgCircuitBreakerRepo(pg)
    source = SourceName.PUBMED
    until = datetime.now(UTC) + timedelta(seconds=3600)
    await breaker.trip(source, until)
    seen = await breaker.open_until(source)
    assert seen is not None
    assert seen == until  # timestamptz round-trips exactly
    # An already-past open_until reads as closed.
    await breaker.trip(source, datetime.now(UTC) - timedelta(seconds=1))
    assert await breaker.open_until(source) is None


async def test_breaker_trip_preserves_the_failure_counter(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    breaker = PgCircuitBreakerRepo(pg)
    source = SourceName.ARXIV
    for _ in range(5):
        await breaker.record_failure(source)
    await breaker.trip(source, datetime.now(UTC) + timedelta(minutes=10))
    assert await breaker.record_failure(source) == 6


async def test_breaker_state_is_per_source(pg: async_sessionmaker[AsyncSession]) -> None:
    breaker = PgCircuitBreakerRepo(pg)
    await breaker.trip(SourceName.S2, datetime.now(UTC) + timedelta(minutes=10))
    assert await breaker.open_until(SourceName.S2) is not None
    assert await breaker.open_until(SourceName.CROSSREF) is None


# --- wiring ----------------------------------------------------------------------


async def test_build_pg_repos_returns_protocol_conforming_trio(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    cache, limiter, breaker = build_pg_repos(pg)
    assert isinstance(cache, PgCacheRepo)
    assert isinstance(limiter, PgRateLimitRepo)
    assert isinstance(breaker, PgCircuitBreakerRepo)
    # And they really work over the shared sessionmaker.
    await cache.set("wire", _response(), ttl_s=60.0)
    assert (await cache.get("wire")) is not None
    assert await limiter.acquire(SourceName.S2, 1.0, 1) == 0.0
    assert await breaker.record_failure(SourceName.S2) == 1
