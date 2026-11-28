"""T26: index ``external_cache.expires_at`` and the AIMD ``current_rate`` column (design §6.2).

Two changes:

- **Index on ``external_cache.expires_at``** — :meth:`PgCacheRepo.get` filters on it and the new
  daily ``evict_expired`` maintenance job (``paperz.worker``) deletes by it, so the TTL column
  is indexed.
- **``rate_limit_buckets.current_rate``** (nullable double) — the AIMD-adapted rate of the shared
  token bucket (T26): ``NULL`` means "the configured max"; :meth:`PgRateLimitRepo.acquire`
  clamps it into ``[floor, configured max]`` when refilling and :meth:`PgRateLimitRepo.adjust_rate`
  moves it (halved on a 429, small step up on a 2xx), shared by every process. The configured
  rate stays the ceiling, so the S2 key's allowance is never exceeded (license §5.1, §13.1).

Revision ID: 0009
Revises: 0007
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# Chained after T14's 0007; T17's 0008 (seed defaults) merges later and chains after this one.
revision: str = "0009"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_external_cache_expires_at",
        "external_cache",
        ["expires_at"],
        unique=False,
    )
    op.add_column(
        "rate_limit_buckets",
        sa.Column("current_rate", sa.Double(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("rate_limit_buckets", "current_rate")
    op.drop_index("ix_external_cache_expires_at", table_name="external_cache")
