"""T6: Procrastinate's own SQL schema (design §6.7 "Other work").

Procrastinate keeps its jobs in SQL next to ours (the ``maintenance`` lane runs on them), but in
its **own Postgres schema** ``procrastinate``, so paperz's ``public`` schema stays exactly what
T1's models and tests expect. This migration applies Procrastinate's bundled schema verbatim —
:meth:`procrastinate.schema.SchemaManager.get_schema` reads ``procrastinate/sql/schema.sql``
from the installed package — with ``search_path`` pointed at the new schema, so the worker always
runs the exact schema the installed Procrastinate version expects.

The bundled schema is one multi-statement script, which asyncpg (Alembic's driver here) cannot
run as a single prepared statement, so ``upgrade`` applies it over a short-lived psycopg
connection to the same database (psycopg is already a dependency; the DSN is derived from the
migration bind). ``downgrade`` drops the whole schema, which removes its tables, types,
functions, triggers and indexes.

Procrastinate connections (the worker's connector) must use the same search_path; see
:func:`paperz.worker.procrastinate_dsn`.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-26
"""

from collections.abc import Sequence

import psycopg
from procrastinate.schema import SchemaManager

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The Postgres schema Procrastinate's objects live in (its tables, types, functions).
SCHEMA_NAME = "procrastinate"


def _psycopg_dsn() -> str:
    """The migration bind's URL as a psycopg DSN (same database, plain driver)."""
    url = op.get_bind().engine.url
    dsn = url.render_as_string(hide_password=False)
    if dsn.startswith("postgresql+asyncpg://"):
        dsn = "postgresql://" + dsn[len("postgresql+asyncpg://") :]
    return dsn


def upgrade() -> None:
    with psycopg.connect(_psycopg_dsn(), autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA_NAME}")
        # Unqualified names in the bundled schema land in the first schema of the search_path.
        conn.execute(f"SET search_path TO {SCHEMA_NAME}, public")
        conn.execute(SchemaManager.get_schema())


def downgrade() -> None:
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE")
