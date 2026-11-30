"""T31: seed the version-1 prompt templates of the sprint-3 label and review tasks.

Inserts the five version-1 ACTIVE ``prompt_templates`` rows shipped in
``paperz.llm.defaults.labels`` / ``paperz.llm.defaults.reviews`` — ``label_paper``,
``label_dedup``, ``review_update``, ``review_notes``, ``review_rebuild`` (design §6.5c, §6.8,
§12; planning/2026-11-30-sprint-3.md T31) — using the same lightweight ``sa.table`` clauses and
``prompt_template_row`` helper as 0008/0011. The tables and the ``llm_task`` enum (which already
has the five members, T28) come from T14's migration ``0007``; T29's ``0012`` runs before this one
in the merged chain.

Safety / idempotency: a row is inserted only when no row with the same ``(task, version)``
exists yet; existing rows — including deactivated or user-edited ones — are never touched.
``downgrade`` deletes exactly the shipped version-1 rows, identified by task + version + system +
user text (so a user-edited row of the same task/version is left alone), making up/down/up clean
and leaving a database that already got the rows via ``ensure_defaults`` untouched.

Revision ID: 0013
Revises: 0012
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.llm.defaults.seed import (
    LABEL_REVIEW_TEMPLATES,
    label_review_seed_rows,
    prompt_templates_table,
)

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TASK = prompt_templates_table.c.task
_VERSION = prompt_templates_table.c.version
_SYSTEM = prompt_templates_table.c.system
_USER = prompt_templates_table.c.user


def upgrade() -> None:
    bind = op.get_bind()
    rows = label_review_seed_rows()
    tasks = [row["task"] for row in rows]
    existing = {
        (str(task), int(version))
        for task, version in bind.execute(
            sa.select(_TASK, _VERSION).where(_TASK.in_(tasks), _VERSION == 1)
        )
    }
    missing = [row for row in rows if (str(row["task"]), row["version"]) not in existing]
    if missing:
        op.bulk_insert(prompt_templates_table, missing)


def downgrade() -> None:
    # Delete exactly the shipped v1 rows (task + version + system + user text compared), so a
    # user-edited row of the same task/version is never removed.
    for template in LABEL_REVIEW_TEMPLATES:
        op.execute(
            prompt_templates_table.delete().where(
                template.task == _TASK,
                template.version == _VERSION,
                template.system == _SYSTEM,
                template.user == _USER,
            )
        )
