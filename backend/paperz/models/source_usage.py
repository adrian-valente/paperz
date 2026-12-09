"""External API usage per day, source and outcome (sprint 5 follow-up S2, migration 0019).

One row per ``(day, source, outcome)``: ``requests`` counts the events of that outcome and
``total_ms`` sums the time the requests that reached the network spent waiting for the source
(cache hits and breaker rejections add 0). :class:`paperz.core.source_usage.PgSourceUsageRecorder`
increments a row with one ``INSERT ... ON CONFLICT DO UPDATE`` per event, from
:class:`paperz.core.http.SourceHttpClient`; ``GET /usage/sources`` aggregates it
(:mod:`paperz.admin.source_usage`). Counts only: never a URL, a key or a response body (the S2
license, design §13.1).

``source`` and ``outcome`` are plain text (the values of ``SourceName`` and
``paperz.core.source_usage.SourceOutcome``), so a new source or outcome needs no enum migration.
``day`` is the UTC calendar day of the request.
"""

from datetime import date

from sqlalchemy import BigInteger, Date, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from paperz.models import Base


class SourceUsageDaily(Base):
    """``source_usage_daily``: one counter per UTC day, external source and request outcome."""

    __tablename__ = "source_usage_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(Text, primary_key=True)
    outcome: Mapped[str] = mapped_column(Text, primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, server_default="0")
    total_ms: Mapped[int] = mapped_column(BigInteger, server_default="0")
