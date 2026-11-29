"""T17: seed the default paper types, citation types and prompt templates (version 1, active).

Inserts the version-1 active rows shipped in ``paperz.llm.defaults`` (design §6.5 tables, §12
prompts) into ``paper_types``, ``citation_types`` and ``prompt_templates``. The tables and the
``llm_task`` enum are created by T14's migration ``0007``; this migration does **not** import
T14's models — it uses the lightweight ``sa.table(...)`` clauses from ``paperz.llm.defaults.seed``
with the binding column names of the shared schema agreement, and ``op.bulk_insert``.

Revision ID: 0008
Revises: 0009
Create Date: 2026-11-28

Idempotency: rows whose (key|task, version) already exist are skipped, and ``downgrade`` deletes
exactly the version-1 rows with the default keys/tasks, so up/down/up is clean and a database that
already got the rows via ``ensure_defaults`` is left untouched.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.llm.defaults.seed import (
    citation_types_table,
    default_seed_rows,
    paper_types_table,
    prompt_templates_table,
)

revision: str = "0008"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    rows = default_seed_rows()
    for table, key_name, table_rows in (
        (paper_types_table, "key", rows.paper_types),
        (citation_types_table, "key", rows.citation_types),
        (prompt_templates_table, "task", rows.prompt_templates),
    ):
        key_column = table.c[key_name]
        keys = [row[key_name] for row in table_rows]
        existing = {
            (str(key), version)
            for key, version in bind.execute(
                sa.select(key_column, table.c.version).where(
                    key_column.in_(keys), table.c.version == table_rows[0]["version"]
                )
            )
        }
        missing = [
            row for row in table_rows if (str(row[key_name]), row["version"]) not in existing
        ]
        if missing:
            op.bulk_insert(table, missing)


def downgrade() -> None:
    rows = default_seed_rows()
    for table, key_name, table_rows in (
        (paper_types_table, "key", rows.paper_types),
        (citation_types_table, "key", rows.citation_types),
        (prompt_templates_table, "task", rows.prompt_templates),
    ):
        keys = [row[key_name] for row in table_rows]
        op.execute(table.delete().where(sa.and_(table.c[key_name].in_(keys), table.c.version == 1)))
