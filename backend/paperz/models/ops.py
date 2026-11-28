"""Ops tables (design §4.6, §6.2): external response cache, per-source rate-limit buckets and
the runtime ``settings`` key/value store.

The Postgres implementations of ``contracts.repos.CacheRepo`` / ``RateLimitRepo`` are T3's job;
these tables are their storage.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Double, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import SettingKey, SourceName
from paperz.models import Base
from paperz.models.enums import setting_key, source_name


class ExternalCache(Base):
    """design §6.2 ``external_cache``: cached HTTP response, keyed by method + URL + body hash
    (T3 builds the key). Keys never contain secrets — in particular no S2 API key (design
    §13.1). ``response`` holds the ``contracts.repos.CachedResponse`` shape as JSON."""

    __tablename__ = "external_cache"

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
    by all worker processes (T3 updates it in one statement so the bucket is race-free)."""

    __tablename__ = "rate_limit_buckets"

    source: Mapped[SourceName] = mapped_column(source_name, primary_key=True)
    tokens: Mapped[float] = mapped_column(Double, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Setting(Base):
    """design §4.6 ``settings``: runtime-tunable key/value store (unlike ``core.settings``, which
    is process config from env vars). Migration 0002 seeds ``exploration.max_depth = 2`` and
    ``queue.concurrency = 1`` (``contracts.domain.SettingKey``); migration 0006 then sets
    ``exploration.max_depth`` to ``1`` (the sprint-1 close decision: depth 1 is the permanent
    default), but only where the value is still the seeded 2."""

    __tablename__ = "settings"

    key: Mapped[SettingKey] = mapped_column(setting_key, primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
