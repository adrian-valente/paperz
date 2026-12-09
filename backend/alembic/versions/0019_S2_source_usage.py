"""S2: external API usage per day, source and outcome.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-09

Adds ``source_usage_daily`` (model ``paperz.models.source_usage.SourceUsageDaily``): one counter
row per ``(day, source, outcome)`` with ``requests`` and ``total_ms`` (the time requests that
reached the network spent on the source). ``paperz.core.http.SourceHttpClient`` increments it with
one ``INSERT ... ON CONFLICT DO UPDATE`` per request, cache hit or breaker rejection;
``GET /usage/sources`` reads it. ``source`` and ``outcome`` are text columns (the values of
``SourceName`` and ``paperz.core.source_usage.SourceOutcome``). Counts only: no URL, key or body.

Downgrade drops the table (the counters are lost; nothing else depends on them).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.models import NAMING_CONVENTION

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

source_usage_daily = sa.Table(
    "source_usage_daily",
    _metadata,
    sa.Column("day", sa.Date(), primary_key=True),
    sa.Column("source", sa.Text(), primary_key=True),
    sa.Column("outcome", sa.Text(), primary_key=True),
    sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("total_ms", sa.BigInteger(), nullable=False, server_default="0"),
)


def upgrade() -> None:
    source_usage_daily.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    source_usage_daily.drop(op.get_bind(), checkfirst=True)
