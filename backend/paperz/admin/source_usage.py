"""External API usage aggregation (sprint 5 follow-up S2; ``GET /usage/sources``).

Reads ``source_usage_daily`` (written by :class:`paperz.core.source_usage.PgSourceUsageRecorder`)
for a range of UTC days and folds the rows into per-source or per-day buckets in Python: the
table holds at most one row per day, source and outcome, so a year is a few thousand rows. The
breaker state comes from ``source_breakers`` (one row per source).
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.core.source_usage import NETWORK_OUTCOMES, SourceOutcome
from paperz.models.source_breakers import SourceBreaker
from paperz.models.source_usage import SourceUsageDaily
from paperz.schemas.usage import (
    SourceOutcomeCounts,
    SourceUsageBucket,
    SourceUsageDay,
    SourceUsageGroup,
    SourceUsageResponse,
    SourceUsageStats,
)

#: The external metadata sources, in display order; each gets a bucket even when never called.
EXTERNAL_SOURCES: tuple[SourceName, ...] = (
    SourceName.S2,
    SourceName.CROSSREF,
    SourceName.ARXIV,
    SourceName.BIORXIV,
    SourceName.PUBMED,
    SourceName.UNPAYWALL,
)

_ERROR_OUTCOMES = frozenset(
    {SourceOutcome.CLIENT_ERROR, SourceOutcome.SERVER_ERROR, SourceOutcome.NETWORK_ERROR}
)
_KNOWN_OUTCOMES = frozenset(outcome.value for outcome in SourceOutcome)


@dataclass
class _Tally:
    """Running sums of one bucket: events per outcome and the network time."""

    events: Counter[str] = field(default_factory=Counter)
    total_ms: int = 0

    def add(self, outcome: str, requests: int, total_ms: int) -> None:
        self.events[outcome] += requests
        self.total_ms += total_ms

    def count(self, outcomes: Iterable[SourceOutcome]) -> int:
        return sum(self.events[outcome.value] for outcome in outcomes)


def _stats(tally: _Tally) -> SourceUsageStats:
    requests = tally.count(NETWORK_OUTCOMES)
    cache_hits = tally.events[SourceOutcome.CACHE_HIT.value]
    looked_up = requests + cache_hits
    return SourceUsageStats(
        requests=requests,
        cache_hits=cache_hits,
        errors=tally.count(_ERROR_OUTCOMES),
        rate_limited=tally.events[SourceOutcome.RATE_LIMITED.value],
        cache_hit_rate=cache_hits / looked_up if looked_up > 0 else None,
        mean_latency_ms=tally.total_ms / requests if requests > 0 else None,
        # Outcomes this version does not know (written by a newer one) stay out of the counts.
        outcomes=SourceOutcomeCounts(
            **{name: n for name, n in tally.events.items() if name in _KNOWN_OUTCOMES}
        ),
    )


def _day_point(day: date, tally: _Tally) -> SourceUsageDay:
    return SourceUsageDay(
        day=day,
        requests=tally.count(NETWORK_OUTCOMES),
        cache_hits=tally.events[SourceOutcome.CACHE_HIT.value],
        errors=tally.count(_ERROR_OUTCOMES),
        rate_limited=tally.events[SourceOutcome.RATE_LIMITED.value],
    )


async def _open_breakers(session: AsyncSession) -> dict[str, datetime]:
    """Sources whose breaker is open now (database clock), with when it closes."""
    rows = await session.execute(
        select(SourceBreaker.source, SourceBreaker.open_until).where(
            SourceBreaker.open_until > func.now()
        )
    )
    return {SourceName(source).value: until for source, until in rows if until is not None}


async def aggregate_source_usage(
    session: AsyncSession,
    group: SourceUsageGroup,
    from_: date | None,
    to: date | None,
) -> SourceUsageResponse:
    """Usage of the external sources on the UTC days ``[from_, to)`` (unbounded sides when
    ``None``), by source or by day, with the totals of the range."""
    stmt = select(
        SourceUsageDaily.day,
        SourceUsageDaily.source,
        SourceUsageDaily.outcome,
        SourceUsageDaily.requests,
        SourceUsageDaily.total_ms,
    )
    if from_ is not None:
        stmt = stmt.where(SourceUsageDaily.day >= from_)
    if to is not None:
        stmt = stmt.where(SourceUsageDaily.day < to)
    rows = (await session.execute(stmt)).all()

    totals = _Tally()
    by_source: dict[str, _Tally] = {}
    by_day: dict[date, _Tally] = {}
    by_source_day: dict[str, dict[date, _Tally]] = {}
    for day, source, outcome, requests, total_ms in rows:
        totals.add(outcome, requests, total_ms)
        by_source.setdefault(source, _Tally()).add(outcome, requests, total_ms)
        by_day.setdefault(day, _Tally()).add(outcome, requests, total_ms)
        by_source_day.setdefault(source, {}).setdefault(day, _Tally()).add(
            outcome, requests, total_ms
        )

    buckets: list[SourceUsageBucket]
    if group == SourceUsageGroup.SOURCE:
        known = [source.value for source in EXTERNAL_SOURCES]
        keys = known + sorted(key for key in by_source if key not in known)
        breakers = await _open_breakers(session)
        buckets = [
            SourceUsageBucket(
                key=key,
                days=[
                    _day_point(day, tally)
                    for day, tally in sorted(by_source_day.get(key, {}).items())
                ],
                breaker_open_until=breakers.get(key),
                **_stats(by_source.get(key, _Tally())).model_dump(),
            )
            for key in keys
        ]
    else:
        buckets = [
            SourceUsageBucket(key=day.isoformat(), **_stats(tally).model_dump())
            for day, tally in sorted(by_day.items())
        ]
    return SourceUsageResponse(
        group=group,
        from_=from_,
        to=to,
        buckets=buckets,
        totals=_stats(totals),
    )


__all__ = ["EXTERNAL_SOURCES", "aggregate_source_usage"]
