"""C0 (sprint 7, chat): the ``chat`` value of the ``llm_task`` enum.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-15

Chat model calls are recorded in ``llm_usage`` (and configured in ``llm.models``) under the new
task ``chat``. On a fresh database migration 0002 already created the value from the current
contracts; on a database migrated before sprint 7 (e.g. the live instance at 0024) the value is
added with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` in an autocommit block, the approach 0018
used. The chat tables come in the next migration.

Downgrade keeps the value: Postgres cannot drop an enum value, and an unused value is harmless
(the same choice as 0012 and 0018).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TYPE_NAME = "llm_task"
VALUE = "chat"


def upgrade() -> None:
    context = op.get_context()
    if context.as_sql:  # offline mode: emit the ALTER (IF NOT EXISTS)
        op.execute(f"ALTER TYPE {TYPE_NAME} ADD VALUE IF NOT EXISTS '{VALUE}'")
        return
    bind = op.get_bind()
    existing = {
        row[0]
        for row in bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = :name"
            ),
            {"name": TYPE_NAME},
        )
    }
    if VALUE in existing:
        return
    with context.autocommit_block():
        op.execute(f"ALTER TYPE {TYPE_NAME} ADD VALUE IF NOT EXISTS '{VALUE}'")


def downgrade() -> None:
    """The enum value stays (see the module docstring)."""
