"""Real multi-process tests for the Postgres repos in ``paperz.core.source_repos``.

Two OS processes (``multiprocessing`` with the ``spawn`` start method) run against this
worktree's test database (``make test`` sets ``PAPERZ_DATABASE_URL``; tests are marked ``db``)
and show that:

- the per-source token bucket is **shared**: two processes counting grants over the same time
  window together get ``burst + rate * window`` tokens, no more (the row lock serializes the
  refill-and-take);
- a circuit breaker **tripped in one process is seen by the other**, including the exact
  consecutive-failure count, and **closes again** when ``open_until`` passes;
- a cache entry written by one process is readable (and an expired one is not) in the other.

These tests commit real rows, so they clean up the ops tables themselves (before and after);
they cannot use the rolled-back ``db_session`` fixture.
"""

import asyncio
import multiprocessing as mp
import os
import time
from datetime import UTC, datetime, timedelta
from multiprocessing.queues import Queue as MpQueue
from multiprocessing.synchronize import Barrier as MpBarrier
from typing import Any

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CachedResponse
from paperz.core.source_repos import PgCacheRepo, PgCircuitBreakerRepo, PgRateLimitRepo
from paperz.models.ops import ExternalCache, RateLimitBucket
from paperz.models.source_breakers import SourceBreaker

pytestmark = pytest.mark.db

# Rate-limit scenario: over a 1.5 s window with 10 tokens/s and a burst of 2, two processes may
# together take at most ~burst + rate * window tokens (plus scheduling slack).
RATE = 10.0
BURST = 2
WINDOW_S = 1.5

# Breaker scenario: the child records 5 failures and trips for 1.5 s.
TRIP_FAILURES = 5
TRIP_OPEN_S = 1.5


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


def _clean_ops_tables(db_url: str) -> None:
    async def go() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False).begin() as session:
                await session.execute(delete(SourceBreaker))
                await session.execute(delete(RateLimitBucket))
                await session.execute(delete(ExternalCache))
        finally:
            await engine.dispose()

    asyncio.run(go())


def _rate_worker(
    db_url: str,
    source: SourceName,
    barrier: MpBarrier,
    queue: MpQueue[int],
) -> None:
    """Child process: count token grants over WINDOW_S once both processes are released."""

    async def go() -> int:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgRateLimitRepo(async_sessionmaker(engine, expire_on_commit=False))
            barrier.wait(timeout=60)
            grants = 0
            start = time.monotonic()
            while time.monotonic() - start < WINDOW_S:
                wait_s = await repo.acquire(source, RATE, BURST)
                if wait_s <= 0.0:
                    grants += 1
                else:
                    await asyncio.sleep(min(wait_s, 0.02))
            return grants
        finally:
            await engine.dispose()

    queue.put(asyncio.run(go()))


def _trip_worker(
    db_url: str,
    source: SourceName,
    queue: MpQueue[str],
) -> None:
    """Child process: record TRIP_FAILURES consecutive failures, then trip the breaker."""

    async def go() -> str:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgCircuitBreakerRepo(async_sessionmaker(engine, expire_on_commit=False))
            for _ in range(TRIP_FAILURES):
                await repo.record_failure(source)
            until = datetime.now(UTC) + timedelta(seconds=TRIP_OPEN_S)
            await repo.trip(source, until)
            return until.isoformat()
        finally:
            await engine.dispose()

    queue.put(asyncio.run(go()))


def _cache_worker(db_url: str, queue: MpQueue[None]) -> None:
    """Child process: write one fresh and one expired cache entry."""

    async def go() -> None:
        engine = create_async_engine(db_url, poolclass=NullPool)
        try:
            repo = PgCacheRepo(async_sessionmaker(engine, expire_on_commit=False))
            await repo.set(
                "mp-fresh",
                CachedResponse(
                    status=200,
                    body='{"from": "child"}',
                    content_type="application/json",
                    fetched_at=datetime.now(UTC),
                ),
                ttl_s=3600.0,
            )
            await repo.set(
                "mp-stale",
                CachedResponse(
                    status=200, body="old", content_type="text/plain", fetched_at=datetime.now(UTC)
                ),
                ttl_s=-1.0,
            )
        finally:
            await engine.dispose()

    asyncio.run(go())
    queue.put(None)


async def _observe_breaker(db_url: str, source: SourceName) -> dict[str, Any]:
    """Parent process: watch the breaker tripped by the child, then watch it close."""
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        repo = PgCircuitBreakerRepo(async_sessionmaker(engine, expire_on_commit=False))
        # Wait until the child's trip becomes visible (shared across processes).
        seen: datetime | None = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            seen = await repo.open_until(source)
            if seen is not None:
                break
            await asyncio.sleep(0.025)
        if seen is None:
            raise AssertionError("the breaker tripped by the child process was never visible")
        assert seen > datetime.now(UTC), "open_until must be in the future while open"
        # The failure counter is shared too: the child's 5 failures plus ours = 6.
        failures = await repo.record_failure(source)
        # Then the breaker closes again once open_until passes.
        closed = False
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            if await repo.open_until(source) is None:
                closed = True
                break
            await asyncio.sleep(0.025)
        return {"seen": seen, "failures_after_child": failures, "closed_again": closed}
    finally:
        await engine.dispose()


def test_shared_rate_limit_is_respected_across_two_processes() -> None:
    db_url = _db_url()
    source = SourceName.CROSSREF
    _clean_ops_tables(db_url)
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(3)  # both children + the parent start the window together
    queue: MpQueue[int] = ctx.Queue()
    procs = [
        ctx.Process(target=_rate_worker, args=(db_url, source, barrier, queue)) for _ in range(2)
    ]
    try:
        for proc in procs:
            proc.start()
        barrier.wait(timeout=60)  # release both children at the same instant
        grants = [queue.get(timeout=120) for _ in range(2)]
        for proc in procs:
            proc.join(timeout=120)
        assert all(proc.exitcode == 0 for proc in procs), [proc.exitcode for proc in procs]
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
        _clean_ops_tables(db_url)

    total = sum(grants)
    # Both processes got some tokens (the bucket is shared, not per-process) ...
    assert all(g >= 1 for g in grants), grants
    # ... and together they took at most burst + rate * window (+ slack for the window edge):
    # the row lock prevented them from spending the same token twice. The lower bound only checks
    # that the shared bucket keeps granting; on a slow CI runner the polling loop can miss a few
    # refills, so it is half the nominal rate.
    assert RATE * WINDOW_S / 2 <= total <= BURST + RATE * WINDOW_S + 1.0, (
        f"grants={grants}, total={total}, expected ~{BURST + RATE * WINDOW_S}"
    )


def test_breaker_tripped_in_one_process_is_seen_by_the_other_then_closes() -> None:
    db_url = _db_url()
    source = SourceName.ARXIV
    _clean_ops_tables(db_url)
    ctx = mp.get_context("spawn")
    queue: MpQueue[str] = ctx.Queue()
    proc = ctx.Process(target=_trip_worker, args=(db_url, source, queue))
    try:
        proc.start()
        result = asyncio.run(_observe_breaker(db_url, source))
        proc.join(timeout=60)
        assert proc.exitcode == 0
        tripped_until = datetime.fromisoformat(queue.get(timeout=30))
    finally:
        if proc.is_alive():
            proc.terminate()
        _clean_ops_tables(db_url)

    assert result["seen"] == tripped_until  # the parent saw the child's exact open_until
    assert result["failures_after_child"] == TRIP_FAILURES + 1  # shared failure counter
    assert result["closed_again"] is True  # and the breaker closed again after open_until


def test_cache_written_by_one_process_is_read_by_the_other() -> None:
    db_url = _db_url()
    _clean_ops_tables(db_url)
    ctx = mp.get_context("spawn")
    queue: MpQueue[None] = ctx.Queue()
    proc = ctx.Process(target=_cache_worker, args=(db_url, queue))
    try:
        proc.start()
        queue.get(timeout=60)  # wait for the child to commit its rows
        proc.join(timeout=60)
        assert proc.exitcode == 0

        async def read() -> tuple[CachedResponse | None, CachedResponse | None]:
            engine = create_async_engine(db_url, poolclass=NullPool)
            try:
                repo = PgCacheRepo(async_sessionmaker(engine, expire_on_commit=False))
                return await repo.get("mp-fresh"), await repo.get("mp-stale")
            finally:
                await engine.dispose()

        fresh, stale = asyncio.run(read())
    finally:
        if proc.is_alive():
            proc.terminate()
        _clean_ops_tables(db_url)

    assert fresh is not None and fresh.body == '{"from": "child"}'
    assert stale is None  # expired rows are never returned, in any process
