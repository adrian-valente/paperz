"""Adversarial review tests for T3b's Postgres repos (``paperz.core.source_repos``).

Goal: try to break cross-process correctness that the task's own tests may have missed —
over-granting of rate-limit tokens on a fresh bucket under a first-use race, exactness of
the breaker's failure counter under concurrent processes, cache upsert races and TTL
overwrite semantics. Like the task's tests, these commit real rows, so they clean the ops
tables themselves and cannot use the rolled-back ``db_session`` fixture.
"""

import asyncio
import multiprocessing as mp
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from multiprocessing.queues import Queue as MpQueue
from multiprocessing.synchronize import Barrier as MpBarrier

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CachedResponse
from paperz.core.ratelimit import RateLimitSpec, acquire_token
from paperz.core.source_repos import PgCacheRepo, PgCircuitBreakerRepo, PgRateLimitRepo
from paperz.models.ops import ExternalCache, RateLimitBucket
from paperz.models.source_breakers import SourceBreaker

pytestmark = pytest.mark.db


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


async def _clean(session: AsyncSession) -> None:
    await session.execute(delete(SourceBreaker))
    await session.execute(delete(RateLimitBucket))
    await session.execute(delete(ExternalCache))


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker.begin() as session:
        await _clean(session)
    yield sessionmaker
    async with sessionmaker.begin() as session:
        await _clean(session)
    await engine.dispose()


def _response(body: str = "{}") -> CachedResponse:
    return CachedResponse(
        status=200, body=body, content_type="application/json", fetched_at=datetime.now(UTC)
    )


# --- rate limiter: fresh-bucket first-use race across processes ------------------


def _fresh_bucket_worker(
    db_url: str, source: SourceName, burst: int, barrier: MpBarrier, queue: MpQueue[int]
) -> None:
    """Child: hammer acquire() on a not-yet-existing bucket right after the barrier."""

    async def go() -> int:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgRateLimitRepo(async_sessionmaker(engine, expire_on_commit=False))
            barrier.wait(timeout=60)
            grants = 0
            for _ in range(10):
                if await repo.acquire(source, rate_per_s=1e-9, burst=burst) == 0.0:
                    grants += 1
            return grants
        finally:
            await engine.dispose()

    queue.put(asyncio.run(go()))


def test_fresh_bucket_never_over_grants_across_processes() -> None:
    """4 processes race acquire() on a fresh bucket (burst=5, negligible rate): exactly 5 grants."""
    db_url = _db_url()
    source = SourceName.S2
    burst = 5

    async def clean() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                await s.execute(delete(RateLimitBucket))
        finally:
            await engine.dispose()

    asyncio.run(clean())
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(5)  # 4 children + parent
    queue: MpQueue[int] = ctx.Queue()
    procs = [
        ctx.Process(target=_fresh_bucket_worker, args=(db_url, source, burst, barrier, queue))
        for _ in range(4)
    ]
    try:
        for p in procs:
            p.start()
        barrier.wait(timeout=60)
        grants = [queue.get(timeout=120) for _ in range(4)]
        for p in procs:
            p.join(timeout=120)
        assert all(p.exitcode == 0 for p in procs), [p.exitcode for p in procs]
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
        asyncio.run(clean())

    total = sum(grants)
    assert total == burst, (
        f"expected exactly {burst} grants on a fresh bucket, got {grants} ({total})"
    )


async def test_in_process_contention_grants_exactly_burst(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """30 concurrent acquires (separate connections/transactions) on burst=7: exactly 7 grants."""
    limiter = PgRateLimitRepo(pg)
    source = SourceName.ARXIV
    results = await asyncio.gather(
        *[limiter.acquire(source, rate_per_s=1e-9, burst=7) for _ in range(30)]
    )
    assert results.count(0.0) == 7
    assert all(w > 0.0 for w in results if w != 0.0)


async def test_acquire_token_end_to_end_waits_for_refill(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """acquire_token() over the Pg repo really paces: 5 tokens at 10/s (burst 1) take >= ~0.4 s."""
    limiter = PgRateLimitRepo(pg)
    spec = RateLimitSpec(rate_per_s=10.0, burst=1)
    start = time.monotonic()
    for _ in range(5):
        await acquire_token(limiter, SourceName.CROSSREF, spec)
    elapsed = time.monotonic() - start
    assert 0.35 <= elapsed <= 10.0, f"5 tokens at 10/s took {elapsed:.3f}s (expected ~0.4s)"


# --- circuit breaker: exact counter under concurrent processes -------------------


def _failure_worker(
    db_url: str, source: SourceName, barrier: MpBarrier, queue: MpQueue[int]
) -> None:
    """Child: record 25 failures as fast as possible after the barrier."""

    async def go() -> int:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgCircuitBreakerRepo(async_sessionmaker(engine, expire_on_commit=False))
            barrier.wait(timeout=60)
            last = 0
            for _ in range(25):
                last = await repo.record_failure(source)
            return last
        finally:
            await engine.dispose()

    queue.put(asyncio.run(go()))


def test_concurrent_record_failure_across_processes_counts_exactly() -> None:
    """4 processes x 25 concurrent failures: the counter must end at exactly 100."""
    db_url = _db_url()
    source = SourceName.BIORXIV

    async def clean() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                await s.execute(delete(SourceBreaker))
        finally:
            await engine.dispose()

    asyncio.run(clean())
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(4)
    queue: MpQueue[int] = ctx.Queue()
    procs = [
        ctx.Process(target=_failure_worker, args=(db_url, source, barrier, queue)) for _ in range(4)
    ]
    try:
        for p in procs:
            p.start()
        lasts = [queue.get(timeout=120) for _ in range(4)]
        for p in procs:
            p.join(timeout=120)
        assert all(p.exitcode == 0 for p in procs), [p.exitcode for p in procs]
        # The largest returned count must already be the true total: no increment was lost.
        assert max(lasts) == 100, lasts

        async def read_count() -> tuple[int, int]:
            engine = create_async_engine(db_url, poolclass=NullPool)
            try:
                async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                    row = (
                        await s.execute(
                            select(SourceBreaker.consecutive_failures).where(
                                SourceBreaker.source == source
                            )
                        )
                    ).scalar_one()
                    repo = PgCircuitBreakerRepo(async_sessionmaker(engine, expire_on_commit=False))
                    after = await repo.record_failure(source)
                    return int(row), after
            finally:
                await engine.dispose()

        stored, after = asyncio.run(read_count())
        assert stored == 100, stored
        assert after == 101, after
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
        asyncio.run(clean())


def _hammer_worker(
    db_url: str, source: SourceName, burst: int, tries: int, barrier: MpBarrier, queue: MpQueue[int]
) -> None:
    """Child: `tries` acquire() calls on a fresh bucket as fast as possible after the barrier."""

    async def go() -> int:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgRateLimitRepo(async_sessionmaker(engine, expire_on_commit=False))
            barrier.wait(timeout=60)
            grants = 0
            for _ in range(tries):
                if await repo.acquire(source, rate_per_s=1e-9, burst=burst) == 0.0:
                    grants += 1
            return grants
        finally:
            await engine.dispose()

    queue.put(asyncio.run(go()))


def test_heavy_contention_on_fresh_bucket_never_over_grants() -> None:
    """8 processes x 25 acquires on a fresh bucket (burst=10): exactly 10 grants."""
    db_url = _db_url()
    source = SourceName.UNPAYWALL
    burst = 10

    async def clean() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                await s.execute(delete(RateLimitBucket))
        finally:
            await engine.dispose()

    asyncio.run(clean())
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(9)  # 8 children + parent
    queue: MpQueue[int] = ctx.Queue()
    procs = [
        ctx.Process(target=_hammer_worker, args=(db_url, source, burst, 25, barrier, queue))
        for _ in range(8)
    ]
    try:
        for p in procs:
            p.start()
        barrier.wait(timeout=60)
        grants = [queue.get(timeout=180) for _ in range(8)]
        for p in procs:
            p.join(timeout=180)
        assert all(p.exitcode == 0 for p in procs), [p.exitcode for p in procs]
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
        asyncio.run(clean())

    total = sum(grants)
    assert total == burst, f"expected exactly {burst} grants, got {grants} (total {total})"


async def test_open_until_is_none_after_failures_without_trip(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """A row created by record_failure has open_until NULL: the read must filter it, not crash."""
    breaker = PgCircuitBreakerRepo(pg)
    source = SourceName.S2
    assert await breaker.record_failure(source) == 1
    assert await breaker.open_until(source) is None


async def test_trip_with_naive_datetime_is_treated_as_utc(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """A naive `until` must not crash and must read back as the same instant in UTC."""
    breaker = PgCircuitBreakerRepo(pg)
    source = SourceName.PUBMED
    naive = datetime(2031, 1, 1, 12, 0, 0)  # naive
    await breaker.trip(source, naive)
    seen = await breaker.open_until(source)
    assert seen == naive.replace(tzinfo=UTC)


# --- cache: upsert races and TTL overwrite semantics -----------------------------


def _cache_set_worker(
    db_url: str, key: str, body: str, barrier: MpBarrier, queue: MpQueue[None]
) -> None:
    """Child: set the same cache key concurrently with the other child."""

    async def go() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgCacheRepo(async_sessionmaker(engine, expire_on_commit=False))
            barrier.wait(timeout=60)
            await repo.set(key, _response(body=body), ttl_s=3600.0)
        finally:
            await engine.dispose()

    asyncio.run(go())
    queue.put(None)


def test_concurrent_cache_set_same_key_from_two_processes_is_a_clean_upsert() -> None:
    """Two processes set the same key at the same instant: no error, exactly one row, one body."""
    db_url = _db_url()
    key = "review-race-key"

    async def clean() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                await s.execute(delete(ExternalCache))
        finally:
            await engine.dispose()

    async def read_rows() -> list[tuple[str, str]]:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as s:
                rows = (
                    await s.execute(
                        select(ExternalCache.key, ExternalCache.response["body"].as_string())
                    )
                ).all()
                return [(str(k), str(b)) for k, b in rows]
        finally:
            await engine.dispose()

    asyncio.run(clean())
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    queue: MpQueue[None] = ctx.Queue()
    procs = [
        ctx.Process(target=_cache_set_worker, args=(db_url, key, f"body-{i}", barrier, queue))
        for i in range(2)
    ]
    try:
        for p in procs:
            p.start()
        for _ in range(2):
            queue.get(timeout=120)
        for p in procs:
            p.join(timeout=120)
        assert all(p.exitcode == 0 for p in procs), [p.exitcode for p in procs]
        rows = asyncio.run(read_rows())
    finally:
        for p in procs:
            if p.is_alive():
                p.terminate()
        asyncio.run(clean())

    assert len(rows) == 1, rows
    assert rows[0][0] == key
    assert rows[0][1] in ("body-0", "body-1")


async def test_cache_reset_with_shorter_ttl_actually_expires(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """Re-setting a key with a shorter TTL must shorten the row's life (expires_at is updated)."""
    cache = PgCacheRepo(pg)
    await cache.set("k", _response(body="v1"), ttl_s=3600.0)
    assert (await cache.get("k")) is not None
    await cache.set("k", _response(body="v2"), ttl_s=-1.0)  # now expired
    assert await cache.get("k") is None
    assert await cache.evict_expired() == 1


async def test_cache_evict_expired_keeps_rows_expiring_in_the_future(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    cache = PgCacheRepo(pg)
    await cache.set("a", _response(), ttl_s=3600.0)
    await cache.set("b", _response(), ttl_s=0.5)
    assert await cache.evict_expired() == 0
    await asyncio.sleep(0.6)
    assert await cache.evict_expired() == 1
    assert await cache.get("a") is not None
    assert await cache.get("b") is None
