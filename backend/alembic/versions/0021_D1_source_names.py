"""D1 (follow-up round): the ``source_name`` enum gains ``datacite`` and ``landing_page``.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-13

``datacite`` is the new DataCite metadata source (``sources/datacite.py``); ``landing_page``
marks metadata paperz read off a paper's own landing page when no catalogue knows the paper
(the resolve step's page-metadata fallback, ``pipeline/resolve_url.py``). Both are added with
``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` inside an **autocommit block**, the approach
0012/0017/0020 used (a value added by ``ALTER TYPE`` cannot be used before its transaction
commits; on fresh databases 0002 already created the type from the live contracts, so the
adds are guarded no-ops there).

Downgrade leaves both values in place: PostgreSQL has no ``ALTER TYPE ... DROP VALUE``, so the
added enum values cannot be removed (the same rule 0017/0018/0020 used) — the downgrade is a
no-op on the type.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The values this revision adds to ``source_name``.
_NEW_VALUES = ("datacite", "landing_page")


def _existing_enum_values(bind: sa.engine.Connection, type_name: str) -> set[str]:
    return set(
        bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = :type_name"
            ),
            {"type_name": type_name},
        ).scalars()
    )


def upgrade() -> None:
    context = op.get_context()
    bind = op.get_bind()
    existing = _existing_enum_values(bind, "source_name")
    adds = [
        f"ALTER TYPE source_name ADD VALUE IF NOT EXISTS '{value}'"
        for value in _NEW_VALUES
        if value not in existing
    ]
    if not adds:
        return
    if context.as_sql:  # offline mode: just emit the ALTERs
        for add in adds:
            op.execute(add)
    else:
        with context.autocommit_block():
            for add in adds:
                op.execute(add)


def downgrade() -> None:
    # PostgreSQL cannot drop enum values, so the added ``datacite`` / ``landing_page`` values
    # stay in place (inert) — the same rule 0017/0018/0020 used. Nothing else to undo.
    pass
