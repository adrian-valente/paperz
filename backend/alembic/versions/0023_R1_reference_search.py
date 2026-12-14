"""R1 (follow-up round 2026-12-14, reference resolution): the search status of a raw citation
edge — ``citations.search_status`` / ``search_attempts`` / ``searched_at``.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-14

Title search moves out of the parse step into the periodic ``reference-search`` Procrastinate
job (queue ``references``, own worker, advisory lock, ~45 s / ~40 queries per run). A raw edge
(``cited_id IS NULL``) now carries where that job stands with it:

- enum ``reference_search_status``: ``pending``, ``no_match``, ``web``, ``not_searchable``;
- ``citations.search_status`` — NULL for linked edges and for raw edges of **non-library**
  papers stored before 0023; a partial index on ``citing_id WHERE search_status = 'pending'``;
- ``citations.search_attempts int NOT NULL DEFAULT 0`` and ``citations.searched_at
  timestamptz NULL``.

**Data:** every raw edge of a **library paper** (``citing_id`` in the library) becomes
``pending`` — the job reclassifies (web / not-searchable) and resolves them from the stored
``raw_*`` columns, no re-parse needed. Raw edges of non-library papers and linked edges stay
NULL.

The enum type is created only when missing (guarded ``DO`` block, the 0016 pattern): on fresh
databases migration 0002 already created ``reference_search_status`` from the live ``PG_ENUMS``,
and databases migrated before R1 get it here.

Downgrade drops the index, the three columns and the type.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.models.enums import PG_ENUMS

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ENUM_TYPE = "reference_search_status"


def _create_enum_type(type_name: str) -> None:
    """Create a PG enum type only when missing (PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``).

    A guarded ``DO`` block works both online and offline and inside a transaction, so the
    upgrade is safe on fresh databases (where 0002 already created the type from the live
    ``PG_ENUMS``) and on databases migrated before this revision.
    """
    values = ", ".join(repr(value) for value in PG_ENUMS[type_name])
    op.execute(
        f"DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
        f"WHERE n.nspname = 'public' AND t.typname = '{type_name}') THEN "
        f"CREATE TYPE {type_name} AS ENUM ({values}); "
        f"END IF; END $$;"
    )


def upgrade() -> None:
    # On fresh databases 0002 already created the type from the live PG_ENUMS; the guard makes
    # this a no-op there and creates it on databases migrated before R1.
    _create_enum_type(ENUM_TYPE)
    op.add_column(
        "citations",
        sa.Column(
            "search_status",
            sa.Enum(ENUM_TYPE, name=ENUM_TYPE, native_enum=True),
            nullable=True,
        ),
    )
    op.add_column(
        "citations",
        sa.Column("search_attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("citations", sa.Column("searched_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_citations_search_pending",
        "citations",
        ["citing_id"],
        unique=False,
        postgresql_where=sa.text("search_status = 'pending'"),
    )
    # Data: every raw edge of a library paper is pending for the background job; raw edges of
    # non-library papers and linked edges stay NULL.
    op.execute(
        "UPDATE citations c SET search_status = 'pending' "
        "WHERE c.cited_id IS NULL "
        "AND EXISTS (SELECT 1 FROM papers p WHERE p.id = c.citing_id AND p.in_library)"
    )


def downgrade() -> None:
    op.drop_index("ix_citations_search_pending", table_name="citations")
    op.drop_column("citations", "searched_at")
    op.drop_column("citations", "search_attempts")
    op.drop_column("citations", "search_status")
    op.execute(f"DROP TYPE {ENUM_TYPE}")
