"""Storage-side interfaces for T3's HTTP layer, so T3 can start before T1's tables exist.
T3 ships the Postgres implementations once T1 merges; the in-memory fakes live in ``fakes``."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from paperz.contracts.domain import SourceName


@dataclass(frozen=True)
class CachedResponse:
    status: int
    body: str
    content_type: str | None
    fetched_at: datetime


class CacheRepo(Protocol):
    """Response cache (``external_cache`` table). Keys never contain secrets (design §13.1)."""

    async def get(self, key: str) -> CachedResponse | None:
        """``None`` when missing or expired."""
        ...

    async def set(self, key: str, response: CachedResponse, ttl_s: float) -> None: ...


class RateLimitRepo(Protocol):
    """Token bucket per source, shared by all processes (``rate_limit_buckets`` table)."""

    async def acquire(self, source: SourceName, rate_per_s: float, burst: int) -> float:
        """Try to take one token. Returns 0.0 if taken, else the seconds to wait before retrying."""
        ...


class CircuitBreakerRepo(Protocol):
    """Per-source circuit breaker state shared by all processes (design §6.2)."""

    async def record_failure(self, source: SourceName) -> int:
        """Returns the number of consecutive failures, including this one."""
        ...

    async def record_success(self, source: SourceName) -> None: ...

    async def open_until(self, source: SourceName) -> datetime | None:
        """When the breaker closes again, or ``None`` if it is closed."""
        ...

    async def trip(self, source: SourceName, until: datetime) -> None: ...
