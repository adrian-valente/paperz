"""R6: reference reconciliation and the LLM check for ambiguous references.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-05

Adds (follow-up round R4-R7, planning/2026-12-04-sprint-4.md, row References):

- ``reference_checks`` (new model module ``paperz.models.references``): one row per ambiguous
  reference item of a citing paper - ``citing_id`` (FK papers CASCADE), ``citation_id`` (FK
  citations SET NULL, nullable), ``kind`` / ``state`` / ``verdict`` / ``basis`` / ``work_kind``
  (text columns holding the ``paperz.contracts.references`` enum values, like
  ``citations.sources``), ``item_key`` (stable item identity within the paper; partial unique
  index on ``(citing_id, item_key) WHERE state = 'pending'``), ``reference_json`` (the reference
  as written) / ``candidate_json`` (the candidate, nullable), the verdict fields
  (``verdict`` / ``basis`` / ``work_kind`` / ``confidence`` / ``reason`` / ``model`` /
  ``prompt_version`` / ``decided_at``) and timestamps. The deterministic layer records pending
  rows; the ``check_references`` analysis sub-step decides and applies them; a re-parse
  supersedes the paper's pending rows. ``basis`` (R6c) is the positive evidence a
  ``different_work`` verdict stated - a ``link_check`` unlinks its S2 edge only on an allowed
  basis (see ``paperz.contracts.references.DifferentWorkBasis``).
- The enum values ``check_references`` of the pre-existing ``llm_task`` and
  ``analysis_substep`` types, added with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` inside an
  **autocommit block** before they are used (a value added by ``ALTER TYPE`` cannot be used
  before its transaction commits - the approach 0012 used): on fresh databases 0002 already
  created both values from the live contracts, on databases migrated before R6 (e.g. the live
  instance at 0017) they are missing.
- The seeded active ``prompt_templates`` row of the ``check_references`` task
  (version 3, the R6c prompt)
  (``paperz.llm.defaults.references.CHECK_REFERENCES_TEMPLATE``), inserted only when no row
  with that (task, version) exists - a user-edited prompt of the task is never overwritten.
- ``llm.models`` is **merged**: the new task gets the default chat model
  (``mistral/mistral-large-4``) when missing; existing entries (including custom ones) are
  never overwritten.

Downgrade drops the table and deletes the seeded prompt row only where it still carries the
shipped text. The enum **values** added by ``ALTER TYPE`` cannot be removed (PostgreSQL has no
``ALTER TYPE ... DROP VALUE``) and are left in place, inert at 0017 - on fresh databases
0002 created them itself, so removing them would corrupt 0002's downgrade rule; the
``llm.models`` entry merged by the upgrade is likewise left (the same rule 0012 used for the
sprint-3 task keys).
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import DEFAULT_LLM_MODEL
from paperz.contracts.references import ReferenceCheckState
from paperz.llm.defaults.references import CHECK_REFERENCES_TEMPLATE
from paperz.models import NAMING_CONVENTION

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub definitions of the pre-existing tables this migration references, so the foreign keys
# resolve when the new table is created. They are never created from this metadata.
for _existing_table in ("papers", "citations"):
    sa.Table(_existing_table, _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: The pre-existing enum types that gain the R6 value (R6 extended the contracts).
EXTENDED_ENUM_TYPES = ("llm_task", "analysis_substep")

#: The one value this migration may need to add to each of them.
NEW_ENUM_VALUES = {
    "llm_task": LlmTask.CHECK_REFERENCES.value,
    "analysis_substep": AnalysisSubstepName.CHECK_REFERENCES.value,
}

reference_checks = sa.Table(
    "reference_checks",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
    sa.Column(
        "citing_id",
        sa.Uuid(),
        sa.ForeignKey("papers.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column(
        "citation_id",
        sa.Uuid(),
        sa.ForeignKey("citations.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column("state", sa.Text(), nullable=False, server_default=ReferenceCheckState.PENDING.value),
    sa.Column("item_key", sa.Text(), nullable=False),
    sa.Column("reference_json", postgresql.JSONB(), nullable=False),
    sa.Column("candidate_json", postgresql.JSONB(), nullable=True),
    sa.Column("verdict", sa.Text(), nullable=True),
    sa.Column("basis", sa.Text(), nullable=True),
    sa.Column("work_kind", sa.Text(), nullable=True),
    sa.Column("confidence", sa.Float(), nullable=True),
    sa.Column("reason", sa.Text(), nullable=True),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("decided_at", TIMESTAMPTZ, nullable=True),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Index("ix_reference_checks_citing_id", "citing_id"),
    sa.Index("ix_reference_checks_citation_id", "citation_id"),
    sa.Index(
        "uq_reference_checks_pending_item",
        "citing_id",
        "item_key",
        unique=True,
        postgresql_where=sa.text("state = 'pending'"),
    ),
)


def _existing_enum_values(bind: sa.engine.Connection, type_name: str) -> set[str]:
    return set(
        bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = :type_name"
            ),
            {"type_name": type_name},
        ).scalars()
    )


def _ensure_enum_values() -> None:
    """Add the R6 ``check_references`` value to ``llm_task`` / ``analysis_substep`` when the
    database was migrated before R6 extended the contracts (e.g. the live instance at 0017),
    in an autocommit block so the seeds below can use the values in this migration's
    transaction. No-op on fresh databases (0002 created the values from the live contracts)
    and in offline mode."""
    context = op.get_context()
    if context.as_sql:  # offline mode: just emit the ALTERs (IF NOT EXISTS)
        for type_name, value in NEW_ENUM_VALUES.items():
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")
        return
    bind = op.get_bind()
    missing: list[tuple[str, str]] = []
    for type_name, value in NEW_ENUM_VALUES.items():
        if value not in _existing_enum_values(bind, type_name):
            missing.append((type_name, value))
    if not missing:
        return
    with context.autocommit_block():
        for type_name, value in missing:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")


def _seed_prompt_template(bind: sa.engine.Connection) -> None:
    """Insert the active ``check_references`` prompt row (version 2) when no row with that
    (task, version) exists (a user-edited row of the task is never overwritten)."""
    t = CHECK_REFERENCES_TEMPLATE
    exists = bind.execute(
        sa.text(
            "SELECT 1 FROM prompt_templates "
            "WHERE task = CAST(:task AS llm_task) AND version = :version"
        ),
        {"task": t.task.value, "version": t.version},
    ).first()
    if exists is not None:
        return
    bind.execute(
        sa.text(
            'INSERT INTO prompt_templates (task, version, system, "user", active) '
            "VALUES (CAST(:task AS llm_task), :version, :system, :user, true)"
        ),
        {
            "task": t.task.value,
            "version": t.version,
            "system": t.system,
            "user": t.user,
        },
    )


def _merge_llm_models(bind: sa.engine.Connection) -> None:
    """Add the ``check_references`` task to the stored ``llm.models`` JSON when missing, never
    overwriting an existing entry (the user may have changed models)."""
    key = LlmTask.CHECK_REFERENCES.value
    row = bind.execute(
        sa.text("SELECT value FROM settings WHERE key = CAST('llm.models' AS setting_key)")
    ).first()
    if row is None:
        bind.execute(
            sa.text(
                "INSERT INTO settings (key, value) "
                "VALUES (CAST('llm.models' AS setting_key), CAST(:value AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"value": json.dumps({key: DEFAULT_LLM_MODEL})},
        )
        return
    current = dict(row[0]) if row[0] is not None else {}
    if key in current:
        return
    merged = {**current, key: DEFAULT_LLM_MODEL}
    bind.execute(
        sa.text(
            "UPDATE settings SET value = CAST(:value AS jsonb), updated_at = now() "
            "WHERE key = CAST('llm.models' AS setting_key)"
        ),
        {"value": json.dumps(merged)},
    )


def upgrade() -> None:
    bind = op.get_bind()
    # The R6 enum values of the pre-existing llm_task / analysis_substep types (autocommit
    # block, so the seeds below can use them in this transaction).
    _ensure_enum_values()
    reference_checks.create(bind, checkfirst=True)
    _seed_prompt_template(bind)
    _merge_llm_models(bind)


def downgrade() -> None:
    bind = op.get_bind()
    # Delete the seeded prompt row only where it still carries the shipped text (a user-edited
    # row of the same task/version is never removed).
    t = CHECK_REFERENCES_TEMPLATE
    bind.execute(
        sa.text(
            "DELETE FROM prompt_templates "
            "WHERE task = CAST(:task AS llm_task) AND version = :version "
            'AND system = :system AND "user" = :user'
        ),
        {"task": t.task.value, "version": t.version, "system": t.system, "user": t.user},
    )
    # NOTE: the llm_task / analysis_substep values added by ALTER TYPE are NOT removed - enum
    # values cannot be dropped, and on fresh databases 0002 created them itself. They are
    # inert at 0017. The llm.models entry merged by the upgrade is likewise NOT removed (the
    # same rule 0012 used for the sprint-3 task keys: a downgrade must not touch a settings row
    # a later migration's downgrade rule would otherwise expect intact).
    reference_checks.drop(bind, checkfirst=True)
