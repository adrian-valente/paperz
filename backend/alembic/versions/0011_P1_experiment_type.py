"""P1: the seventh default paper type ``experiment`` and the ``classify_type`` template v2.

Adds what the polish round P1 ships on top of 0008's version-1 seed (design §6.5a; user feedback
after the sprint-2 demo):

- the ``experiment`` paper type (version 1, active) — a paper that creates the conditions to test
  a stated hypothesis, as opposed to an ``observation`` paper, which collects/measures data and is
  generally hypothesis-agnostic. Inserted **only when no ``paper_types`` row with key
  ``experiment`` exists at all**, so a user-created type with that key is never overwritten;
- the ``classify_type`` prompt template **version 2** (the v1 text plus the
  experiment-vs-observation decision rule), inserted as an inactive row and activated **only when
  the currently active ``classify_type`` row is still exactly the shipped v1** (system+user
  compared with what 0008 seeded). A user-edited active template stays active — user prompts are
  never overwritten — and a notice is logged instead.

No other taxonomy row is touched (the live database has user edits, e.g. an Observation v2).
Adding a type changes the ``classify_type`` ``prompt_version``, so existing classify_type outputs
become stale; nothing is reprocessed here.

``downgrade`` removes exactly what ``upgrade`` inserted: the ``experiment`` row when it is still
the shipped one, and the ``classify_type`` v2 row when it is still the shipped one (re-activating
the shipped v1 row first when the upgrade had activated v2). Rows the user created or edited in the
meantime are left alone.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-30
"""

import logging
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa

from alembic import op
from paperz.contracts.domain import LlmTask
from paperz.llm.defaults.paper_types import EXPERIMENT
from paperz.llm.defaults.seed import (
    paper_type_row,
    paper_types_table,
    prompt_template_row,
    prompt_templates_table,
)
from paperz.llm.defaults.templates import (
    CLASSIFY_TYPE_SYSTEM,
    CLASSIFY_TYPE_TEMPLATE_V2,
    CLASSIFY_TYPE_USER,
)

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_TASK = prompt_templates_table.c.task
_VERSION = prompt_templates_table.c.version
_SYSTEM = prompt_templates_table.c.system
_USER = prompt_templates_table.c.user
_ACTIVE = prompt_templates_table.c.active

_V1_TEXT = (CLASSIFY_TYPE_SYSTEM, CLASSIFY_TYPE_USER)
_V2 = CLASSIFY_TYPE_TEMPLATE_V2
_V2_TEXT = (_V2.system, _V2.user)


def _active_classify_type_rows(bind: sa.engine.Connection) -> list[tuple[int, str, str]]:
    """``(version, system, user)`` of the currently active ``classify_type`` rows (at most one,
    per the partial unique index — but read all to be safe)."""
    rows = bind.execute(
        sa.select(_VERSION, _SYSTEM, _USER).where(_TASK == LlmTask.CLASSIFY_TYPE, _ACTIVE.is_(True))
    )
    return [(int(version), str(system), str(user)) for version, system, user in rows]


def upgrade() -> None:
    bind = op.get_bind()

    # --- 1) the `experiment` paper type: insert only when the key does not exist at all --------
    key_exists = bind.execute(
        sa.select(paper_types_table.c.key).where(paper_types_table.c.key == EXPERIMENT.key)
    ).first()
    if key_exists is None:
        op.bulk_insert(paper_types_table, [paper_type_row(EXPERIMENT)])
    else:
        logger.info(
            "0011: a paper_types row with key %r already exists — left untouched", EXPERIMENT.key
        )

    # --- 2) the classify_type template v2: insert when missing --------------------------------
    v2_exists = bind.execute(
        sa.select(_VERSION).where(_TASK == LlmTask.CLASSIFY_TYPE, _V2.version == _VERSION)
    ).first()
    if v2_exists is None:
        op.bulk_insert(prompt_templates_table, [prompt_template_row(_V2, active=False)])

    # --- 3) activate v2 only if the active classify_type row is still exactly the shipped v1 ---
    active_rows = _active_classify_type_rows(bind)
    if any(tuple(text) == _V1_TEXT for _, *text in active_rows):
        # The active template is the pristine shipped v1: deactivate it (by task+version+text, so
        # a user-edited row can never match) and activate v2.
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.CLASSIFY_TYPE,
                _VERSION == 1,
                _V1_TEXT[0] == _SYSTEM,
                _V1_TEXT[1] == _USER,
            )
            .values(active=False)
        )
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.CLASSIFY_TYPE,
                _V2.version == _VERSION,
                _V2_TEXT[0] == _SYSTEM,
                _V2_TEXT[1] == _USER,
            )
            .values(active=True)
        )
        logger.info("0011: classify_type template v2 activated (the active v1 was the shipped one)")
    elif any(version == _V2.version and tuple(text) == _V2_TEXT for version, *text in active_rows):
        logger.info("0011: classify_type template v2 already active — nothing to do")
    else:
        logger.warning(
            "0011: the active classify_type template is not the shipped v1 (user-edited) — "
            "left active; the v2 row was inserted inactive and user prompts are never overwritten"
        )


def _experiment_row_matches_shipped(bind: sa.engine.Connection, shipped: dict[str, Any]) -> bool:
    """Whether the ``experiment`` row currently in the table is exactly the shipped one (i.e. the
    row this migration inserted — content columns compared, ``active`` ignored since the user may
    have toggled it)."""
    row = bind.execute(
        sa.select(
            paper_types_table.c.name,
            paper_types_table.c.description,
            paper_types_table.c.summary_schema,
            paper_types_table.c.summary_instructions,
            paper_types_table.c.secondary_fields,
            paper_types_table.c.version,
        ).where(paper_types_table.c.key == EXPERIMENT.key)
    ).first()
    if row is None:
        return False
    name, description, summary_schema, instructions, secondary_fields, version = row
    return (
        int(version) == int(shipped["version"])
        and str(name) == shipped["name"]
        and str(description) == shipped["description"]
        and dict(summary_schema) == shipped["summary_schema"]
        and str(instructions) == shipped["summary_instructions"]
        and list(secondary_fields) == list(shipped["secondary_fields"])
    )


def downgrade() -> None:
    bind = op.get_bind()

    # --- 1) template v2: re-activate the shipped v1 if we activated v2, then remove our v2 row --
    active_rows = _active_classify_type_rows(bind)
    if any(version == _V2.version and tuple(text) == _V2_TEXT for version, *text in active_rows):
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.CLASSIFY_TYPE,
                _V2.version == _VERSION,
                _V2_TEXT[0] == _SYSTEM,
                _V2_TEXT[1] == _USER,
            )
            .values(active=False)
        )
        v1_exists = bind.execute(
            sa.select(_VERSION).where(
                _TASK == LlmTask.CLASSIFY_TYPE,
                _VERSION == 1,
                _V1_TEXT[0] == _SYSTEM,
                _V1_TEXT[1] == _USER,
            )
        ).first()
        if v1_exists is not None:
            op.execute(
                prompt_templates_table.update()
                .where(
                    _TASK == LlmTask.CLASSIFY_TYPE,
                    _VERSION == 1,
                    _V1_TEXT[0] == _SYSTEM,
                    _V1_TEXT[1] == _USER,
                )
                .values(active=True)
            )
            logger.info("0011 downgrade: re-activated the shipped classify_type v1")
        else:
            logger.warning(
                "0011 downgrade: classify_type v2 was active but no shipped v1 row exists to "
                "re-activate"
            )
    v2_row = bind.execute(
        sa.select(_SYSTEM, _USER).where(_TASK == LlmTask.CLASSIFY_TYPE, _V2.version == _VERSION)
    ).first()
    if v2_row is not None and (str(v2_row[0]), str(v2_row[1])) == _V2_TEXT:
        op.execute(
            prompt_templates_table.delete().where(
                _TASK == LlmTask.CLASSIFY_TYPE,
                _V2.version == _VERSION,
                _V2_TEXT[0] == _SYSTEM,
                _V2_TEXT[1] == _USER,
            )
        )

    # --- 2) the `experiment` row: remove it only when it is still the shipped one ---------------
    if _experiment_row_matches_shipped(bind, paper_type_row(EXPERIMENT)):
        op.execute(
            paper_types_table.delete().where(
                paper_types_table.c.key == EXPERIMENT.key,
                paper_types_table.c.version == EXPERIMENT.version,
            )
        )
    else:
        logger.info(
            "0011 downgrade: the paper_types row with key %r is not the shipped one — left "
            "untouched",
            EXPERIMENT.key,
        )
