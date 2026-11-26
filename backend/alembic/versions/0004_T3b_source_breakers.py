"""T3b: per-source circuit-breaker state shared across processes (design §6.2).

T1's ``external_cache`` and ``rate_limit_buckets`` already exist; the breaker needs one more
table, ``source_breakers``: one row per source holding the consecutive-failure counter and the
``open_until`` timestamp after which the breaker closes again. ``PgCircuitBreakerRepo``
(``paperz.core.source_repos``) keeps it race-free with single-statement upserts.

Revision ID: 0004
Revises: 0002
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0004"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

TIMESTAMPTZ = sa.DateTime(timezone=True)


def _enum(name: str) -> postgresql.ENUM:
    """Reference to a PG enum type created by migration 0002 (create_type=False)."""
    return postgresql.ENUM(*PG_ENUMS[name], name=name, create_type=False)


source_breakers = sa.Table(
    "source_breakers",
    _metadata,
    sa.Column("source", _enum("source_name"), primary_key=True),
    sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("open_until", TIMESTAMPTZ, nullable=True),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
)


def upgrade() -> None:
    source_breakers.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    source_breakers.drop(op.get_bind(), checkfirst=True)
