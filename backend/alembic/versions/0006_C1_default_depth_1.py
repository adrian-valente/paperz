"""C1 (sprint-1 close): exploration depth 1 is the permanent default (design §6.6).

The user decided that exploration depth **1** is the default from now on (design §6.6 used to
say 2). Migration 0002 still seeds ``exploration.max_depth = 2`` on a fresh database (merged
migrations are immutable), so this migration moves the row to ``1`` — but **only where it is
still the seeded 2**, so a user's own value (e.g. the live instance, or anyone who raised it to
3) is never overridden. ``downgrade`` restores ``2`` only where the value is ``1``, i.e. it
undoes exactly what ``upgrade`` changed on a database that had the seeded value.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "UPDATE settings SET value = '1'::jsonb, updated_at = now() "
        "WHERE key = 'exploration.max_depth'::setting_key AND value = '2'::jsonb"
    )


def downgrade() -> None:
    op.execute(
        "UPDATE settings SET value = '2'::jsonb, updated_at = now() "
        "WHERE key = 'exploration.max_depth'::setting_key AND value = '1'::jsonb"
    )
