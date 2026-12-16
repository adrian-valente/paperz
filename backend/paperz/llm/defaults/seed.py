"""Seed rows and helpers for the default taxonomies and prompt templates.

Migration ``0008`` and the test/fixture helper :func:`ensure_defaults` both use
this module, so the rows exist exactly once. The tables themselves are created by migration
``0007`` (``paperz.models.analysis`` / ``paperz.models.llm``); this module deliberately does **not**
import those models — it declares lightweight ``sa.table(...)`` clauses with the binding column
names, so it works regardless of model-module layout. Migration
``0011`` adds the ``experiment`` type rows (the ``classify_type``
template v2) on top of 0008's seed; migration ``0013`` adds
the version-1 rows of the five label/review task templates; :func:`ensure_defaults` ensures all of
them.

Column notes:
- ``prompt_templates.task`` is the native PG enum ``llm_task`` (created from
  ``LlmTask``). The clause below types the column as that enum (``create_type=False``) so inserts
  render the proper cast under asyncpg; the enum name follows the ``<snake_case>_...`` convention
  of the other enums (``paper_status``, ``queue_item_state``, ...).
- ``id``, ``created_at``, ``updated_at`` and ``created_by`` are left to their server defaults.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import PromptTemplate
from paperz.llm.defaults.chat import CHAT_TEMPLATES
from paperz.llm.defaults.citation_types import DEFAULT_CITATION_TYPES
from paperz.llm.defaults.labels import ACTIVE_LABEL_TEMPLATES, LABEL_TEMPLATES
from paperz.llm.defaults.paper_types import DEFAULT_PAPER_TYPES_V1, EXPERIMENT, PaperTypeDefault
from paperz.llm.defaults.references import REFERENCE_TEMPLATES
from paperz.llm.defaults.reviews import REVIEW_TEMPLATES
from paperz.llm.defaults.templates import (
    CLASSIFY_TYPE_SYSTEM,
    CLASSIFY_TYPE_TEMPLATE_V2,
    CLASSIFY_TYPE_USER,
    DEFAULT_PROMPT_TEMPLATES,
)

LLM_TASK_ENUM = postgresql.ENUM(
    *[task.value for task in LlmTask],
    name="llm_task",
    create_type=False,
)
"""Reference to the ``llm_task`` PG enum (created by migration 0007, not here)."""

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


def paper_type_row(paper_type: PaperTypeDefault) -> dict[str, Any]:
    """One ``paper_types`` insert row (binding column names) for ``paper_type``."""
    return {
        "key": paper_type.key,
        "name": paper_type.name,
        "description": paper_type.description,
        "summary_schema": paper_type.summary_schema,
        "summary_instructions": paper_type.summary_instructions,
        "secondary_fields": list(paper_type.secondary_fields),
        "active": True,
        "version": paper_type.version,
    }


def prompt_template_row(template: PromptTemplate, *, active: bool = True) -> dict[str, Any]:
    """One ``prompt_templates`` insert row (binding column names) for ``template``."""
    return {
        "task": template.task,
        "version": template.version,
        "system": template.system,
        "user": template.user,
        "active": active,
    }


LABEL_REVIEW_TEMPLATES: tuple[PromptTemplate, ...] = LABEL_TEMPLATES + REVIEW_TEMPLATES
"""The five label/review task templates (``label_paper``, ``label_dedup``,
``review_update``, ``review_notes``, ``review_rebuild``) at version 1 — the rows migration
``0013`` seeds."""

REFERENCE_SEED_TEMPLATES: tuple[PromptTemplate, ...] = REFERENCE_TEMPLATES
"""The ``check_references`` task template at version 2 — the row migration
``0018`` seeds."""

CHAT_SEED_TEMPLATES: tuple[PromptTemplate, ...] = CHAT_TEMPLATES
"""The ``chat`` task template at version 1 — the row migration ``0026`` (sprint 7, lane C3)
seeds."""


def label_review_seed_rows() -> list[dict[str, Any]]:
    """The version-1 active ``prompt_templates`` insert rows for the label/review tasks
    (binding column names), in task order — the rows migration ``0013`` inserts."""
    return [prompt_template_row(t) for t in LABEL_REVIEW_TEMPLATES]


def active_label_seed_rows() -> list[dict[str, Any]]:
    """The active-version ``prompt_templates`` insert rows for the label tasks (binding column
    names): ``label_paper`` v2 + ``label_dedup`` v1 — the rows migration ``0022`` activates."""
    return [prompt_template_row(t) for t in ACTIVE_LABEL_TEMPLATES]


def reference_seed_rows() -> list[dict[str, Any]]:
    """The active ``prompt_templates`` insert rows for the reference-check task (version 2,
    binding column names) — the row migration ``0018`` inserts."""
    return [prompt_template_row(t) for t in REFERENCE_SEED_TEMPLATES]


def chat_seed_rows() -> list[dict[str, Any]]:
    """The active version-1 ``prompt_templates`` insert row for the ``chat`` task (binding
    column names) — the row migration ``0026`` inserts."""
    return [prompt_template_row(t) for t in CHAT_SEED_TEMPLATES]


def default_seed_rows() -> SeedRows:
    """The default rows to insert, in table order.

    Only the **version-1** rows of migration ``0008``: paper types come from
    :data:`~paperz.llm.defaults.paper_types.DEFAULT_PAPER_TYPES_V1` (the original six — later
    types such as ``experiment`` are added by their own migrations, so a downgrade of those
    migrations removes exactly what they inserted)."""
    return SeedRows(
        paper_types=[paper_type_row(t) for t in DEFAULT_PAPER_TYPES_V1],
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
        prompt_templates=[prompt_template_row(t) for t in DEFAULT_PROMPT_TEMPLATES],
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


async def _ensure_p1_rows(session: AsyncSession) -> None:
    """Insert the rows migration ``0011_P1_experiment_type`` adds on top of 0008, with the same
    guards: the ``experiment`` paper type only when no row with that key exists, and the
    ``classify_type`` template v2 only activated when the active row of the task is still exactly
    the shipped v1 (a user-edited prompt stays active)."""
    key_exists = (
        await session.execute(
            sa.select(paper_types_table.c.key).where(paper_types_table.c.key == EXPERIMENT.key)
        )
    ).first()
    if key_exists is None:
        await session.execute(paper_types_table.insert().values(**paper_type_row(EXPERIMENT)))

    v2 = CLASSIFY_TYPE_TEMPLATE_V2
    v2_exists = (
        await session.execute(
            sa.select(prompt_templates_table.c.version).where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == v2.version,
            )
        )
    ).first()
    if v2_exists is None:
        await session.execute(
            prompt_templates_table.insert().values(**prompt_template_row(v2, active=False))
        )

    active_rows = (
        await session.execute(
            sa.select(
                prompt_templates_table.c.version,
                prompt_templates_table.c.system,
                prompt_templates_table.c.user,
            ).where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.active.is_(True),
            )
        )
    ).all()
    if any(
        (str(system), str(user)) == (CLASSIFY_TYPE_SYSTEM, CLASSIFY_TYPE_USER)
        for _, system, user in active_rows
    ):
        # deactivate the shipped v1 first (one active row per task), then activate v2
        await session.execute(
            prompt_templates_table.update()
            .where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == 1,
                prompt_templates_table.c.system == CLASSIFY_TYPE_SYSTEM,
                prompt_templates_table.c.user == CLASSIFY_TYPE_USER,
            )
            .values(active=False)
        )
        await session.execute(
            prompt_templates_table.update()
            .where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == v2.version,
                prompt_templates_table.c.system == v2.system,
                prompt_templates_table.c.user == v2.user,
            )
            .values(active=True)
        )


async def _ensure_label_paper_v2(session: AsyncSession) -> None:
    """Insert the ``label_paper`` v2 row on top of 0013's v1 seed, with the same guards as
    :func:`_ensure_p1_rows`: the v2 row only when no row with that version exists, and v2
    activated only when the active ``label_paper`` row is still exactly the shipped v1 (a
    user-edited prompt stays active)."""
    from paperz.llm.defaults.labels import LABEL_PAPER_TEMPLATE, LABEL_PAPER_TEMPLATE_V2

    v2 = LABEL_PAPER_TEMPLATE_V2
    v2_exists = (
        await session.execute(
            sa.select(prompt_templates_table.c.version).where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == v2.version,
            )
        )
    ).first()
    if v2_exists is None:
        await session.execute(
            prompt_templates_table.insert().values(**prompt_template_row(v2, active=False))
        )
    v1 = LABEL_PAPER_TEMPLATE
    active_rows = (
        await session.execute(
            sa.select(
                prompt_templates_table.c.version,
                prompt_templates_table.c.system,
                prompt_templates_table.c.user,
            ).where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.active.is_(True),
            )
        )
    ).all()
    if any((str(system), str(user)) == (v1.system, v1.user) for _, system, user in active_rows):
        # deactivate the shipped v1 first (one active row per task), then activate v2
        await session.execute(
            prompt_templates_table.update()
            .where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == 1,
                prompt_templates_table.c.system == v1.system,
                prompt_templates_table.c.user == v1.user,
            )
            .values(active=False)
        )
        await session.execute(
            prompt_templates_table.update()
            .where(
                prompt_templates_table.c.task == v2.task,
                prompt_templates_table.c.version == v2.version,
                prompt_templates_table.c.system == v2.system,
                prompt_templates_table.c.user == v2.user,
            )
            .values(active=True)
        )


async def ensure_defaults(session: AsyncSession) -> None:
    """Idempotently insert the missing default rows into ``paper_types``, ``citation_types`` and
    ``prompt_templates`` (the tables of migration 0007): the version-1 active rows of
    migration ``0008`` plus the rows of migration ``0011``
    (the ``experiment`` type and the ``classify_type`` template v2, activated only when the active
    template is still the shipped v1) **plus the label/review template rows of migration
    ``0013``**.

    Existing rows are left untouched — including rows a user deactivated (``active=false``): the
    defaults are only a starting point, and re-running this must never re-activate or overwrite a
    human decision. Intended for tests and fixtures that need the shipped defaults back (e.g. after
    deleting them); production databases get the rows from the migrations. Does not commit.
    """
    rows = default_seed_rows()
    for table, key_name, table_rows in (
        (paper_types_table, "key", rows.paper_types),
        (citation_types_table, "key", rows.citation_types),
        (prompt_templates_table, "task", rows.prompt_templates),
    ):
        for row in await _missing_rows(session, table, key_name, table_rows):
            await session.execute(table.insert().values(**row))
    await _ensure_p1_rows(session)
    for row in await _missing_rows(
        session, prompt_templates_table, "task", label_review_seed_rows()
    ):
        await session.execute(prompt_templates_table.insert().values(**row))
    await _ensure_label_paper_v2(session)
    for row in await _missing_rows(session, prompt_templates_table, "task", reference_seed_rows()):
        await session.execute(prompt_templates_table.insert().values(**row))
    for row in await _missing_rows(session, prompt_templates_table, "task", chat_seed_rows()):
        await session.execute(prompt_templates_table.insert().values(**row))
