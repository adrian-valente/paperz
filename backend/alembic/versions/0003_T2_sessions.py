"""T2: server-side sessions table (design §13). The ``users`` / ``invites`` / ``api_tokens``
tables come from migration 0002; sessions are T2's own addition.

Only a SHA-256 hash of the session id is stored (``token_hash``); the raw session id lives only
in the HttpOnly cookie. ``user_sessions`` rows are deleted on logout and expire via
``expires_at``.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.models import NAMING_CONVENTION

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

TIMESTAMPTZ = sa.DateTime(timezone=True)

# Placeholder for the FK target (created by migration 0002); only its name matters here.
users = sa.Table("users", _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

user_sessions = sa.Table(
    "user_sessions",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
    sa.Index("ix_user_sessions_user_id", "user_id"),
)


def upgrade() -> None:
    user_sessions.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    user_sessions.drop(op.get_bind(), checkfirst=True)
