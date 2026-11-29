"""Seed rows and helper for the default taxonomies and prompt templates (T17).

Migration ``0008_T17_seed_defaults`` and the test/fixture helper :func:`ensure_defaults` both use
this module, so the rows exist exactly once. The tables themselves are created by T14's migration
``0007`` (``paperz.models.analysis`` / ``paperz.models.llm``); this module deliberately does **not**
import those models — it declares lightweight ``sa.table(...)`` clauses with the binding column
names of the shared schema agreement, so it works before and after T14 merges.

Column notes:
- ``prompt_templates.task`` is the native PG enum ``llm_task`` (T14 creates the type from
  ``LlmTask``). The clause below types the column as that enum (``create_type=False``) so inserts
  render the proper cast under asyncpg; the enum name follows the ``<snake_case>_...`` convention
  of the sprint-1 enums (``paper_status``, ``queue_item_state``, ...).
- ``id``, ``created_at``, ``updated_at`` and ``created_by`` are left to their server defaults.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.llm.defaults.citation_types import DEFAULT_CITATION_TYPES
from paperz.llm.defaults.paper_types import DEFAULT_PAPER_TYPES
from paperz.llm.defaults.templates import DEFAULT_PROMPT_TEMPLATES

LLM_TASK_ENUM = postgresql.ENUM(
    *[task.value for task in LlmTask],
    name="llm_task",
    create_type=False,
)
"""Reference to T14's ``llm_task`` PG enum (created by migration 0007, not here)."""

paper_types_table = sa.table(
    "paper_types",
    sa.column("key", sa.Text),
    sa.column("name", sa.Text),
    sa.column("description", sa.Text),
    sa.column("summary_schema", postgresql.JSONB),
    sa.column("summary_instructions", sa.Text),
    sa.column("secondary_fields", postgresql.ARRAY(sa.Text)),
    sa.column("active", sa.Boolean),
    sa.column("version", sa.Integer),
)

citation_types_table = sa.table(
    "citation_types",
    sa.column("key", sa.Text),
    sa.column("name", sa.Text),
    sa.column("description", sa.Text),
    sa.column("prompt_hint", sa.Text),
    sa.column("active", sa.Boolean),
    sa.column("version", sa.Integer),
)

prompt_templates_table = sa.table(
    "prompt_templates",
    sa.column("task", LLM_TASK_ENUM),
    sa.column("version", sa.Integer),
    sa.column("system", sa.Text),
    sa.column("user", sa.Text),
    sa.column("active", sa.Boolean),
)


@dataclass(frozen=True)
class SeedRows:
    """The version-1 active default rows, keyed by binding column names (server defaults fill
    ``id``/timestamps)."""

    paper_types: list[dict[str, Any]]
    citation_types: list[dict[str, Any]]
    prompt_templates: list[dict[str, Any]]


def default_seed_rows() -> SeedRows:
    """The default rows to insert, in table order."""
    return SeedRows(
        paper_types=[
            {
                "key": t.key,
                "name": t.name,
                "description": t.description,
                "summary_schema": t.summary_schema,
                "summary_instructions": t.summary_instructions,
                "secondary_fields": list(t.secondary_fields),
                "active": True,
                "version": t.version,
            }
            for t in DEFAULT_PAPER_TYPES
        ],
        citation_types=[
            {
                "key": t.key,
                "name": t.name,
                "description": t.description,
                "prompt_hint": t.prompt_hint,
                "active": True,
                "version": t.version,
            }
            for t in DEFAULT_CITATION_TYPES
        ],
        prompt_templates=[
            {
                "task": t.task,
                "version": t.version,
                "system": t.system,
                "user": t.user,
                "active": True,
            }
            for t in DEFAULT_PROMPT_TEMPLATES
        ],
    )


async def _missing_rows(
    session: AsyncSession,
    table: sa.TableClause,
    key_name: str,
    rows: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The rows whose (key, version) is not present yet."""
    if not rows:
        return []
    key_column = table.c[key_name]
    keys = [row[key_name] for row in rows]
    stmt = sa.select(key_column, table.c.version).where(
        key_column.in_(keys), table.c.version == rows[0]["version"]
    )
    existing = {(str(key), version) for key, version in await session.execute(stmt)}
    return [row for row in rows if (str(row[key_name]), row["version"]) not in existing]


async def ensure_defaults(session: AsyncSession) -> None:
    """Idempotently insert the missing version-1 active default rows into ``paper_types``,
    ``citation_types`` and ``prompt_templates`` (the tables of T14's migration 0007).

    Existing rows are left untouched — including rows a user deactivated (``active=false``): the
    defaults are only a starting point, and re-running this must never re-activate or overwrite a
    human decision. Intended for tests and fixtures; production databases get the rows from
    migration ``0008_T17_seed_defaults``. Does not commit.
    """
    rows = default_seed_rows()
    for table, key_name, table_rows in (
        (paper_types_table, "key", rows.paper_types),
        (citation_types_table, "key", rows.citation_types),
        (prompt_templates_table, "task", rows.prompt_templates),
    ):
        for row in await _missing_rows(session, table, key_name, table_rows):
            await session.execute(table.insert().values(**row))
