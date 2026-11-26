"""Postgres-backed implementations of the T3 storage contracts (design §6.2).

These are the production repos behind :class:`paperz.core.http.SourceHttpClient` and
:func:`paperz.sources.build_sources`; tests of other tasks keep using the in-memory fakes from
``paperz.contracts.fakes``. Each repo takes an ``async_sessionmaker`` and runs **its own short
transaction per call** (``sessionmaker.begin()``) — it never joins a caller's session, so API
requests, the worker and the dispatcher each get independent, committed units of work.

Cross-process correctness (the point of storing this state in Postgres at all):

- **Rate limiter** (``rate_limit_buckets``): refill-and-take happens under a row lock.
  ``INSERT ... ON CONFLICT DO NOTHING`` creates the bucket full on first use, then
  ``SELECT ... FOR UPDATE`` + ``UPDATE`` in one transaction make the refill computation and the
  token take atomic — two processes can never both spend the same token. Times come from the
  database clock (``now()``), not from the app host, so processes with skewed wall clocks still
  share one bucket.
- **Circuit breaker** (``source_breakers``, migration 0004): every state change is a single
  ``INSERT ... ON CONFLICT DO UPDATE`` statement (with ``RETURNING`` for the failure counter), so
  the consecutive-failure count is exact no matter how many processes record failures at once.
- **Cache** (``external_cache``): plain upsert by primary key; reads filter ``expires_at`` in
  SQL so expired rows are never returned, and :meth:`PgCacheRepo.evict_expired` deletes them.

Cache and breaker timestamps are compared against an injectable clock (default: UTC wall clock);
the rate limiter uses the database clock as described above.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import func

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import (
    CachedResponse,
    CacheRepo,
    CircuitBreakerRepo,
    RateLimitRepo,
)
from paperz.models.ops import ExternalCache, RateLimitBucket
from paperz.models.source_breakers import SourceBreaker

__all__ = [
    "PgCacheRepo",
    "PgCircuitBreakerRepo",
    "PgRateLimitRepo",
    "build_pg_repos",
    "utcnow",
]

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    """Timestamptz columns need an aware datetime; treat naive values as UTC."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _response_to_json(response: CachedResponse) -> dict[str, Any]:
    return {
        "status": response.status,
        "body": response.body,
        "content_type": response.content_type,
        "fetched_at": response.fetched_at.isoformat(),
    }


def _response_from_json(payload: dict[str, Any]) -> CachedResponse:
    return CachedResponse(
        status=int(payload["status"]),
        body=str(payload["body"]),
        content_type=payload["content_type"],
        fetched_at=datetime.fromisoformat(str(payload["fetched_at"])),
    )


class PgCacheRepo:
    """``CacheRepo`` on the ``external_cache`` table (design §6.2).

    Keys are method + scrubbed URL + body hash, built by ``paperz.core.http.cache_key`` and never
    contain secrets (design §13.1). ``get`` only returns rows whose ``expires_at`` is still in the
    future; :meth:`evict_expired` physically removes the rest.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], *, clock: Clock = utcnow
    ) -> None:
        self._sessionmaker = sessionmaker
        self._clock = clock

    async def get(self, key: str) -> CachedResponse | None:
        """The cached response, or ``None`` when missing or expired (never returns expired rows)."""
        async with self._sessionmaker.begin() as session:
            payload = (
                await session.execute(
                    select(ExternalCache.response).where(
                        ExternalCache.key == key, ExternalCache.expires_at > self._clock()
                    )
                )
            ).scalar_one_or_none()
        if payload is None:
            return None
        return _response_from_json(payload)

    async def set(self, key: str, response: CachedResponse, ttl_s: float) -> None:
        """Store (or overwrite) ``response`` under ``key`` until ``now + ttl_s``."""
        expires_at = self._clock() + timedelta(seconds=ttl_s)
        payload = _response_to_json(response)
        stmt = (
            insert(ExternalCache)
            .values(
                key=key,
                response=payload,
                fetched_at=_aware(response.fetched_at),
                expires_at=expires_at,
            )
            .on_conflict_do_update(
                index_elements=[ExternalCache.key],
                set_={
                    "response": payload,
                    "fetched_at": _aware(response.fetched_at),
                    "expires_at": expires_at,
                    "updated_at": func.now(),
                },
            )
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)

    async def evict_expired(self) -> int:
        """Delete all rows whose TTL has passed; returns how many rows were removed."""
        async with self._sessionmaker.begin() as session:
            result = cast(
                "CursorResult[Any]",
                await session.execute(
                    delete(ExternalCache).where(ExternalCache.expires_at <= self._clock())
                ),
            )
        return result.rowcount


class PgRateLimitRepo:
    """``RateLimitRepo`` on the ``rate_limit_buckets`` table — one token bucket per source, shared
    by every process (design §6.2).

    :meth:`acquire` is atomic across processes: the bucket row is created full on first use
    (``INSERT ... ON CONFLICT DO NOTHING``), locked with ``SELECT ... FOR UPDATE``, refilled from
    the database clock, and — if a whole token is available — decremented, all inside one
    transaction. Concurrent acquirers serialize on the row lock, so a token can never be spent
    twice.
    """

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def acquire(self, source: SourceName, rate_per_s: float, burst: int) -> float:
        """Try to take one token from ``source``'s bucket.

        Returns ``0.0`` when the token was taken, otherwise the seconds to wait before retrying
        (``(1 - tokens) / rate_per_s``).
        """
        if rate_per_s <= 0:
            raise ValueError(f"rate_per_s must be positive, got {rate_per_s}")
        async with self._sessionmaker.begin() as session:
            # First use: create the bucket full. Concurrent first uses do not conflict.
            await session.execute(
                insert(RateLimitBucket)
                .values(source=source, tokens=float(burst), updated_at=func.now())
                .on_conflict_do_nothing(index_elements=[RateLimitBucket.source])
            )
            row = (
                await session.execute(
                    select(
                        RateLimitBucket.tokens,
                        RateLimitBucket.updated_at,
                        func.now().label("db_now"),
                    )
                    .where(RateLimitBucket.source == source)
                    .with_for_update()
                )
            ).one()
            elapsed_s = (row.db_now - row.updated_at).total_seconds()
            refilled = min(float(burst), row.tokens + elapsed_s * rate_per_s)
            if refilled >= 1.0:
                wait_s = 0.0
                new_tokens = refilled - 1.0
            else:
                new_tokens = refilled
                wait_s = (1.0 - refilled) / rate_per_s
            await session.execute(
                update(RateLimitBucket)
                .where(RateLimitBucket.source == source)
                .values(tokens=new_tokens, updated_at=row.db_now)
            )
        return wait_s


class PgCircuitBreakerRepo:
    """``CircuitBreakerRepo`` on the ``source_breakers`` table (migration 0004, design §6.2).

    Every mutation is one ``INSERT ... ON CONFLICT DO UPDATE`` statement, so the state is exact
    and shared across all processes: a breaker tripped in one worker is immediately open in every
    other, and closes again when ``open_until`` passes.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], *, clock: Clock = utcnow
    ) -> None:
        self._sessionmaker = sessionmaker
        self._clock = clock

    async def record_failure(self, source: SourceName) -> int:
        """Increment the consecutive-failure counter atomically; returns the new count."""
        stmt = (
            insert(SourceBreaker)
            .values(source=source, consecutive_failures=1, open_until=None)
            .on_conflict_do_update(
                index_elements=[SourceBreaker.source],
                set_={
                    "consecutive_failures": SourceBreaker.consecutive_failures + 1,
                    "updated_at": func.now(),
                },
            )
            .returning(SourceBreaker.consecutive_failures)
        )
        async with self._sessionmaker.begin() as session:
            count: int = (await session.execute(stmt)).scalar_one()
        return count

    async def record_success(self, source: SourceName) -> None:
        """Reset the counter and close the breaker (a definitive answer is not a failure)."""
        stmt = (
            insert(SourceBreaker)
            .values(source=source, consecutive_failures=0, open_until=None)
            .on_conflict_do_update(
                index_elements=[SourceBreaker.source],
                set_={
                    "consecutive_failures": 0,
                    "open_until": None,
                    "updated_at": func.now(),
                },
            )
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)

    async def open_until(self, source: SourceName) -> datetime | None:
        """When the breaker closes again, or ``None`` if it is closed (expired trips read as
        closed)."""
        async with self._sessionmaker.begin() as session:
            return (
                await session.execute(
                    select(SourceBreaker.open_until).where(
                        SourceBreaker.source == source, SourceBreaker.open_until > self._clock()
                    )
                )
            ).scalar_one_or_none()

    async def trip(self, source: SourceName, until: datetime) -> None:
        """Open the breaker until ``until`` (the failure counter is preserved)."""
        until = _aware(until)
        stmt = (
            insert(SourceBreaker)
            .values(source=source, consecutive_failures=0, open_until=until)
            .on_conflict_do_update(
                index_elements=[SourceBreaker.source],
                set_={"open_until": until, "updated_at": func.now()},
            )
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)


def build_pg_repos(
    sessionmaker: async_sessionmaker[AsyncSession], *, clock: Clock = utcnow
) -> tuple[CacheRepo, RateLimitRepo, CircuitBreakerRepo]:
    """All three Postgres repos over one session factory — pass them to ``build_sources``:

    ``build_sources(settings, cache=cache, rate_limiter=limiter, breaker=breaker)``.
    """
    return (
        PgCacheRepo(sessionmaker, clock=clock),
        PgRateLimitRepo(sessionmaker),
        PgCircuitBreakerRepo(sessionmaker, clock=clock),
    )
