"""External API usage (sprint 5 follow-up S2): ``GET /usage/sources?from=&to=&group=``.

Aggregated from ``source_usage_daily`` (see :mod:`paperz.core.source_usage` for what each outcome
means). ``requests`` counts the HTTP requests that left the process (every attempt: a retried
call counts each try); cache hits and breaker rejections are counted next to them, never in them.
"""

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class SourceUsageGroup(StrEnum):
    """``source``: one bucket per external source (with its days and breaker state);
    ``day``: one bucket per UTC day, all sources together."""

    SOURCE = "source"
    DAY = "day"


class SourceOutcomeCounts(BaseModel):
    """Events per outcome."""

    ok: int = Field(default=0, ge=0)
    """2xx responses."""
    not_found: int = Field(default=0, ge=0)
    """404: the source answered that it does not have the record."""
    cache_hit: int = Field(default=0, ge=0)
    """Answered from the response cache (or S2's per-identifier cache): no request left."""
    rate_limited: int = Field(default=0, ge=0)
    """429 responses."""
    client_error: int = Field(default=0, ge=0)
    """Other 4xx responses."""
    server_error: int = Field(default=0, ge=0)
    """5xx (and any other unexpected status)."""
    network_error: int = Field(default=0, ge=0)
    """Timeouts and connection errors."""
    breaker_open: int = Field(default=0, ge=0)
    """Refused without a request: the source's circuit breaker was open."""


class SourceUsageStats(BaseModel):
    """The numbers of one bucket (or of the whole range)."""

    requests: int = Field(ge=0)
    """HTTP requests that left the process (``ok`` + ``not_found`` + ``rate_limited`` + the three
    error outcomes)."""
    cache_hits: int = Field(ge=0)
    errors: int = Field(ge=0)
    """``client_error`` + ``server_error`` + ``network_error``."""
    rate_limited: int = Field(ge=0)
    cache_hit_rate: float | None = Field(default=None, ge=0, le=1)
    """``cache_hits / (cache_hits + requests)``; ``None`` when there was neither."""
    mean_latency_ms: float | None = Field(default=None, ge=0)
    """Mean wall time of the requests that left the process; ``None`` without any."""
    outcomes: SourceOutcomeCounts


class SourceUsageDay(BaseModel):
    """One UTC day of one source (the per-day series of a ``source`` bucket)."""

    day: date
    requests: int = Field(ge=0)
    cache_hits: int = Field(ge=0)
    errors: int = Field(ge=0)
    rate_limited: int = Field(ge=0)


class SourceUsageBucket(SourceUsageStats):
    """One source (``group=source``) or one UTC day (``group=day``)."""

    key: str
    """The source (``s2``, ``crossref``, …) or the day (``YYYY-MM-DD``)."""
    days: list[SourceUsageDay] = Field(default_factory=list)
    """``group=source``: the source's days with any event, oldest first. Empty for day buckets."""
    breaker_open_until: datetime | None = None
    """``group=source``: when the source's open circuit breaker closes again; ``None`` when it is
    closed (always ``None`` for day buckets)."""


class SourceUsageResponse(BaseModel):
    """``GET /usage/sources``. With ``group=source``, every external source has a bucket (zeros
    when it was not called), in a fixed order: Semantic Scholar, Crossref, arXiv, bioRxiv,
    PubMed, Unpaywall, then any other recorded source. With ``group=day``, only days with events
    have a bucket, oldest first."""

    model_config = ConfigDict(populate_by_name=True)

    group: SourceUsageGroup
    from_: date | None = Field(default=None, alias="from")
    """Inclusive first UTC day."""
    to: date | None = None
    """Exclusive last UTC day."""
    buckets: list[SourceUsageBucket]
    totals: SourceUsageStats
