"""Circuit-breaker state per source (design §6.2), shared by all worker processes.

Created by migration ``0004`` (T3b); the Postgres implementation of
``contracts.repos.CircuitBreakerRepo`` is :class:`paperz.core.source_repos.PgCircuitBreakerRepo`.
One row per source: ``consecutive_failures`` counts 429/5xx responses since the last success,
and ``open_until`` is set when the breaker trips — calls to the source stop until then.
"""

from datetime import datetime

from sqlalchemy import DateTime, func
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import SourceName
from paperz.models import Base
from paperz.models.enums import source_name


class SourceBreaker(Base):
    """design §6.2 ``source_breakers``: per-source circuit breaker, one row per source."""

    __tablename__ = "source_breakers"

    source: Mapped[SourceName] = mapped_column(source_name, primary_key=True)
    consecutive_failures: Mapped[int] = mapped_column(server_default="0")
    open_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
