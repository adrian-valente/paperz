"""Ops tables (design §4.6, §6.2): external response cache, per-source rate-limit buckets and
the runtime ``settings`` key/value store.

These tables are the storage of the Postgres ``contracts.repos.CacheRepo`` / ``RateLimitRepo``
implementations (:mod:`paperz.core.source_repos`).
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Double, Index, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import SettingKey, SourceName
from paperz.models import Base
from paperz.models.enums import setting_key, source_name


class ExternalCache(Base):
    """design §6.2 ``external_cache``: cached HTTP response, keyed by method + URL + body hash
    (``paperz.core.http.cache_key``). Keys never contain secrets — in particular no S2 API key
    (design §13.1). ``response`` holds the ``contracts.repos.CachedResponse`` shape as JSON.

    ``expires_at`` is indexed (migration 0009): ``PgCacheRepo.get`` filters on it and the daily
    ``evict_expired`` maintenance job deletes by it.
    """

    __tablename__ = "external_cache"
    __table_args__ = (Index("ix_external_cache_expires_at", "expires_at"),)

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    response: Mapped[dict[str, Any]] = mapped_column(JSONB)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RateLimitBucket(Base):
    """design §6.2 ``rate_limit_buckets``: token bucket per source, one row per source, shared
    by all worker processes (``PgRateLimitRepo`` updates it under a row lock, so the bucket is
    race-free).

    ``current_rate`` (migration 0009) is the AIMD-adapted rate the bucket refills with:
    ``NULL`` means "the configured max" (the ``rate_per_s`` passed to ``acquire``), and every
    value is clamped into ``[floor, configured max]`` on read, so the configured rate — never
    above the key's allowance, license §5.1, design §13.1 — stays the ceiling.
    """

    __tablename__ = "rate_limit_buckets"

    source: Mapped[SourceName] = mapped_column(source_name, primary_key=True)
    tokens: Mapped[float] = mapped_column(Double, server_default="0")
    current_rate: Mapped[float | None] = mapped_column(Double, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Setting(Base):
    """design §4.6 ``settings``: runtime-tunable key/value store (unlike ``core.settings``, which
    is process config from env vars). Migration 0002 seeds ``exploration.max_depth = 2`` and
    ``queue.concurrency = 1`` (``contracts.domain.SettingKey``); migration 0006 then sets
    ``exploration.max_depth`` to ``1`` (depth 1 is the permanent default), but only where the
    value is still the seeded 2."""

    __tablename__ = "settings"

    key: Mapped[SettingKey] = mapped_column(setting_key, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
