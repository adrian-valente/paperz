"""External API usage recording (sprint 5 follow-up S2).

Every call of :class:`paperz.core.http.SourceHttpClient` ends in one :class:`SourceOutcome`, which
is counted in ``source_usage_daily`` (one row per UTC day, source and outcome; migration 0019):

- each HTTP attempt that leaves the process (retries are separate attempts): ``ok`` (2xx),
  ``not_found`` (404, a definitive answer), ``rate_limited`` (429), ``client_error`` (any other
  4xx), ``server_error`` (5xx or anything else), ``network_error`` (timeout, connection error),
  with the attempt's wall time added to ``total_ms``;
- ``cache_hit``: a request the response cache (or S2's per-identifier cache) answered, so nothing
  left the process;
- ``breaker_open``: a request refused because the source's circuit breaker is open.

Recording must never fail or slow a request: :class:`PgSourceUsageRecorder` runs one
``INSERT ... ON CONFLICT DO UPDATE`` in its own short transaction, and the HTTP client logs and
swallows any error from it. Counts only: the recorder never sees a URL, a key or a body (the S2
license, design §13.1).
"""

from datetime import date
from enum import StrEnum
from typing import Protocol

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.models.source_usage import SourceUsageDaily

__all__ = [
    "NETWORK_OUTCOMES",
    "PgSourceUsageRecorder",
    "SourceOutcome",
    "SourceUsageRecorder",
    "outcome_for_status",
]


class SourceOutcome(StrEnum):
    """How one call to an external source ended (the ``outcome`` column)."""

    OK = "ok"
    NOT_FOUND = "not_found"
    CACHE_HIT = "cache_hit"
    RATE_LIMITED = "rate_limited"
    CLIENT_ERROR = "client_error"
    SERVER_ERROR = "server_error"
    NETWORK_ERROR = "network_error"
    BREAKER_OPEN = "breaker_open"


#: The outcomes of requests that left the process: they carry a latency in ``total_ms``.
NETWORK_OUTCOMES: frozenset[SourceOutcome] = frozenset(
    {
        SourceOutcome.OK,
        SourceOutcome.NOT_FOUND,
        SourceOutcome.RATE_LIMITED,
        SourceOutcome.CLIENT_ERROR,
        SourceOutcome.SERVER_ERROR,
        SourceOutcome.NETWORK_ERROR,
    }
)


def outcome_for_status(status: int) -> SourceOutcome:
    """The outcome of an HTTP response with status ``status``."""
    if 200 <= status < 300:
        return SourceOutcome.OK
    if status == 404:
        return SourceOutcome.NOT_FOUND
    if status == 429:
        return SourceOutcome.RATE_LIMITED
    if 400 <= status < 500:
        return SourceOutcome.CLIENT_ERROR
    return SourceOutcome.SERVER_ERROR


class SourceUsageRecorder(Protocol):
    """Counts usage events; implementations must be cheap (one statement per event)."""

    async def record(
        self,
        source: str,
        outcome: SourceOutcome,
        *,
        day: date,
        elapsed_ms: int = 0,
        count: int = 1,
    ) -> None:
        """Add ``count`` events of ``outcome`` for ``source`` on ``day`` (UTC), and
        ``elapsed_ms`` to the time spent on the source."""
        ...


class PgSourceUsageRecorder:
    """:class:`SourceUsageRecorder` on ``source_usage_daily``: one upsert in its own transaction
    (never joins a caller's session), atomic across processes."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def record(
        self,
        source: str,
        outcome: SourceOutcome,
        *,
        day: date,
        elapsed_ms: int = 0,
        count: int = 1,
    ) -> None:
        stmt = insert(SourceUsageDaily).values(
            day=day,
            source=source,
            outcome=outcome.value,
            requests=count,
            total_ms=max(0, elapsed_ms),
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[
                SourceUsageDaily.day,
                SourceUsageDaily.source,
                SourceUsageDaily.outcome,
            ],
            set_={
                "requests": SourceUsageDaily.requests + stmt.excluded.requests,
                "total_ms": SourceUsageDaily.total_ms + stmt.excluded.total_ms,
            },
        )
        async with self._sessionmaker.begin() as session:
            await session.execute(stmt)
