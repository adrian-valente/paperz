"""P1: one label vocabulary — label pools removed (follow-up round 2026-12-14, planning
2026-12-12-sprint-6 "Follow-up round (2026-12-14): one label vocabulary (pools removed)").

Labels form **one library-wide vocabulary**: the ``label_pools`` table, ``labels.pool_id``,
``label_aliases.pool_id`` and ``paper_pool_labelings`` of migration 0012 are removed, and one
``label_paper`` call per paper labels it against the whole vocabulary.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-14

Upgrade, in order:

1. **Merge same-name labels across pools.** Same name = same ``lower(trim(name))`` among
   non-merged labels. The survivor is the label with a human assignment (a ``paper_labels`` row
   with ``source = 'human'``) or ``created_by = 'human``; else the one with more non-rejected
   ``paper_labels`` rows on **library** papers; else the oldest. Each other label gets
   ``merged_into = survivor``; its ``paper_labels`` move to the survivor with the same conflict
   rule as :func:`paperz.labels.service.merge_label` (no survivor row for the (paper, source):
   repoint; LLM rows: the higher confidence wins and the loser row is deleted; human rows: a
   non-rejected row wins over a rejected one); its aliases move too, skipping duplicates and the
   survivor's own name; labels previously merged into it are repointed to the survivor; a review
   page moves only when the survivor has none.
2. **Aliases.** Drop ``label_aliases.pool_id``. An alias equal to a live (non-merged) label's
   name, or a repeated alias, is removed. Then unique indexes: ``lower(alias)`` on
   ``label_aliases``, and ``lower(name) WHERE merged_into IS NULL`` on ``labels`` (replacing the
   per-pool ``(pool_id, lower(name))`` index).
3. **Drop the pools.** Drop ``labels.pool_id``, ``paper_pool_labelings`` and ``label_pools``;
   create ``paper_labelings`` (one row per paper: model, prompt_version, labelling_version,
   stale, labelled_at), left empty — every labelling is out of date after this migration and is
   redone by the "Label existing papers" backfill.
4. **Settings and prompt.** Seed ``labels.labelling`` = ``LabellingSettings().model_dump()``
   (default guidance, max 10 labels, version 1) with ``ON CONFLICT DO NOTHING`` (a user's own
   value is never overwritten; the ``setting_key`` enum gains the ``labels.labelling`` value in an
   autocommit block first, for databases whose type predates it). Seed the ``label_paper``
   prompt **v2** (one vocabulary instead of a pool) as active, with v1 kept inactive — inserted
   only when missing, and activated only when the active row is still exactly the shipped v1
   (the 0011 pattern, so a user-edited template stays active).

Downgrade (best effort): recreate ``label_pools`` with one pool **"Labels"** holding every label,
restore ``labels.pool_id`` / ``label_aliases.pool_id`` pointing at it, recreate
``paper_pool_labelings`` from ``paper_labelings`` (pool_version 1), drop ``paper_labelings``,
swap the unique indexes back to their per-pool shapes, delete the ``labels.labelling`` row and
remove the shipped ``label_paper`` v2 row (re-activating the shipped v1 when v2 was active). The
``labels.labelling`` **enum value** cannot be removed (PostgreSQL has no ``ALTER TYPE ... DROP
VALUE``) and is left inert, like 0012's.
"""

import json
import logging
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.labels import LabellingSettings
from paperz.llm.defaults.labels import LABEL_PAPER_TEMPLATE, LABEL_PAPER_TEMPLATE_V2
from paperz.llm.defaults.seed import prompt_template_row, prompt_templates_table

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_TASK = prompt_templates_table.c.task
_VERSION = prompt_templates_table.c.version
_SYSTEM = prompt_templates_table.c.system
_USER = prompt_templates_table.c.user
_ACTIVE = prompt_templates_table.c.active

_V1 = LABEL_PAPER_TEMPLATE
_V2 = LABEL_PAPER_TEMPLATE_V2

#: The pool the downgrade recreates to hold every label.
DOWNGRADE_POOL_NAME = "Labels"

_MERGE_SAME_NAME_SQL = """
DO $$
DECLARE
    grp RECORD;
    loser RECORD;
    survivor_id uuid;
    r RECORD;
BEGIN
    FOR grp IN
        SELECT lower(btrim(name)) AS name_key
        FROM labels
        WHERE merged_into IS NULL
        GROUP BY lower(btrim(name))
        HAVING count(*) > 1
    LOOP
        -- The survivor: a human assignment (a paper_labels row with source = 'human') or
        -- created_by = 'human' wins; else more non-rejected assignments on library papers;
        -- else the oldest.
        SELECT l.id INTO survivor_id
        FROM labels l
        WHERE l.merged_into IS NULL AND lower(btrim(l.name)) = grp.name_key
        ORDER BY
            (EXISTS (SELECT 1 FROM paper_labels pl
                     WHERE pl.label_id = l.id AND pl.source = 'human')
             OR l.created_by = 'user'::label_created_by) DESC,
            (SELECT count(*) FROM paper_labels pl
             JOIN papers p ON p.id = pl.paper_id
             WHERE pl.label_id = l.id AND pl.rejected = false AND p.in_library = true) DESC,
            l.created_at ASC,
            l.id ASC
        LIMIT 1;

        FOR loser IN
            SELECT l.id, l.name
            FROM labels l
            WHERE l.merged_into IS NULL
              AND lower(btrim(l.name)) = grp.name_key
              AND l.id <> survivor_id
        LOOP
            -- paper_labels move with merge_label's conflict rule, per (paper, source).
            FOR r IN SELECT pl.id, pl.paper_id, pl.source, pl.rejected, pl.confidence, pl.rationale
                     FROM paper_labels pl WHERE pl.label_id = loser.id
            LOOP
                IF NOT EXISTS (
                    SELECT 1 FROM paper_labels e
                    WHERE e.paper_id = r.paper_id AND e.label_id = survivor_id
                      AND e.source = r.source
                ) THEN
                    UPDATE paper_labels SET label_id = survivor_id WHERE id = r.id;
                ELSE
                    IF r.source = 'llm' THEN
                        UPDATE paper_labels e
                        SET confidence = r.confidence, rationale = r.rationale
                        WHERE e.paper_id = r.paper_id AND e.label_id = survivor_id
                          AND e.source = 'llm'
                          AND r.confidence IS NOT NULL
                          AND (e.confidence IS NULL OR r.confidence > e.confidence);
                    ELSIF NOT r.rejected THEN
                        UPDATE paper_labels e SET rejected = false
                        WHERE e.paper_id = r.paper_id AND e.label_id = survivor_id
                          AND e.source = 'human' AND e.rejected;
                    END IF;
                    DELETE FROM paper_labels WHERE id = r.id;
                END IF;
            END LOOP;

            -- Aliases move to the survivor, skipping the ones it already has and its own name.
            UPDATE label_aliases
            SET label_id = survivor_id
            WHERE label_id = loser.id
              AND lower(btrim(alias)) NOT IN (
                  SELECT lower(btrim(alias)) FROM label_aliases WHERE label_id = survivor_id)
              AND lower(btrim(alias)) <> lower(btrim(
                  (SELECT name FROM labels WHERE id = survivor_id)));
            DELETE FROM label_aliases WHERE label_id = loser.id;

            -- Labels previously merged into this one now point at the survivor (chained merges).
            UPDATE labels SET merged_into = survivor_id WHERE merged_into = loser.id;

            -- A review page moves only when the survivor has none.
            UPDATE review_pages SET label_id = survivor_id
            WHERE label_id = loser.id
              AND NOT EXISTS (SELECT 1 FROM review_pages WHERE label_id = survivor_id);

            UPDATE labels SET merged_into = survivor_id WHERE id = loser.id;
        END LOOP;
    END LOOP;
END $$;
"""

_DROP_DUPLICATE_ALIASES_SQL = """
DELETE FROM label_aliases WHERE id IN (
    SELECT id FROM (
        SELECT a.id AS id, row_number() OVER (
            PARTITION BY lower(btrim(a.alias))
            ORDER BY (l.merged_into IS NULL) DESC, a.id ASC
        ) AS rn
        FROM label_aliases a
        JOIN labels l ON l.id = a.label_id
    ) ranked
    WHERE ranked.rn > 1
);
"""

_DROP_ALIASES_EQUAL_TO_LIVE_NAMES_SQL = """
DELETE FROM label_aliases a
WHERE EXISTS (
    SELECT 1 FROM labels l
    WHERE l.merged_into IS NULL AND lower(btrim(l.name)) = lower(btrim(a.alias))
);
"""


def _existing_enum_values(bind: sa.engine.Connection, type_name: str) -> set[str]:
    return {
        str(row[0])
        for row in bind.execute(sa.text(f"SELECT unnest(enum_range(NULL::{type_name}))"))
    }


def _ensure_setting_key_value() -> None:
    """Add the ``labels.labelling`` value to the ``setting_key`` enum when missing (autocommit
    block — a value added by ``ALTER TYPE`` cannot be used before its transaction commits). On
    fresh databases 0002 already created the type from the live contracts, so this is a no-op
    there."""
    migration_context = op.get_context()
    bind = op.get_bind()
    existing = _existing_enum_values(bind, "setting_key")
    value = SettingKey.LABELS_LABELLING.value
    if value in existing:
        return
    add = f"ALTER TYPE setting_key ADD VALUE IF NOT EXISTS '{value}'"
    if migration_context.as_sql:  # offline mode: just emit the ALTER
        op.execute(add)
        return
    with migration_context.autocommit_block():
        op.execute(add)


def _active_label_paper_rows(bind: sa.engine.Connection) -> list[tuple[int, str, str]]:
    rows = bind.execute(
        sa.select(_VERSION, _SYSTEM, _USER).where(_TASK == LlmTask.LABEL_PAPER, _ACTIVE.is_(True))
    )
    return [(int(version), str(system), str(user)) for version, system, user in rows]


def _seed_label_paper_v2(bind: sa.engine.Connection) -> None:
    """Insert the shipped ``label_paper`` v2 row when missing, then activate it only when the
    active row is still exactly the shipped v1 (the 0011 pattern — a user-edited template stays
    active and the v2 row is left inactive)."""
    v2_exists = bind.execute(
        sa.select(_VERSION).where(_TASK == LlmTask.LABEL_PAPER, _V2.version == _VERSION)
    ).first()
    if v2_exists is None:
        op.bulk_insert(prompt_templates_table, [prompt_template_row(_V2, active=False)])
    active_rows = _active_label_paper_rows(bind)
    if any((str(system), str(user)) == (_V1.system, _V1.user) for _, system, user in active_rows):
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.LABEL_PAPER,
                _VERSION == 1,
                _V1.system == _SYSTEM,
                _V1.user == _USER,
            )
            .values(active=False)
        )
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.LABEL_PAPER,
                _V2.version == _VERSION,
                _V2.system == _SYSTEM,
                _V2.user == _USER,
            )
            .values(active=True)
        )
        logger.info("0022: label_paper template v2 activated (the active v1 was the shipped one)")
    elif any(
        version == _V2.version and (str(system), str(user)) == (_V2.system, _V2.user)
        for version, system, user in active_rows
    ):
        logger.info("0022: label_paper template v2 already active — nothing to do")
    else:
        logger.warning(
            "0022: the active label_paper template is not the shipped v1 (user-edited) — left "
            "active; the v2 row was inserted inactive and user prompts are never overwritten"
        )


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_setting_key_value()

    # --- 1) merge same-name labels across pools ----------------------------------------------
    bind.execute(sa.text(_MERGE_SAME_NAME_SQL))

    # --- 2) aliases: drop pool scoping, remove collisions, unique on lower(alias) ------------
    bind.execute(sa.text(_DROP_ALIASES_EQUAL_TO_LIVE_NAMES_SQL))
    bind.execute(sa.text(_DROP_DUPLICATE_ALIASES_SQL))
    op.drop_index("uq_label_aliases_pool_alias", table_name="label_aliases")
    op.drop_column("label_aliases", "pool_id")
    op.create_index(
        "uq_label_aliases_alias",
        "label_aliases",
        [sa.text("lower(alias)")],
        unique=True,
    )

    # --- labels: unique on lower(name) among non-merged, drop pool_id ------------------------
    op.drop_index("uq_labels_pool_name", table_name="labels")
    op.drop_index("ix_labels_pool_id", table_name="labels")
    op.create_index(
        "uq_labels_name",
        "labels",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("merged_into IS NULL"),
    )
    op.drop_column("labels", "pool_id")

    # --- 3) drop the pools, create paper_labelings -------------------------------------------
    op.drop_table("paper_pool_labelings")
    op.create_table(
        "paper_labelings",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "paper_id",
            sa.Uuid(),
            sa.ForeignKey("papers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("labelling_version", sa.Integer(), nullable=True),
        sa.Column("stale", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "labelled_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("uq_paper_labelings_paper", "paper_labelings", ["paper_id"], unique=True)
    op.drop_table("label_pools")

    # --- 4) settings row + label_paper prompt v2 ---------------------------------------------
    bind.execute(
        sa.text(
            "INSERT INTO settings (key, value) "
            "VALUES (CAST(:key AS setting_key), CAST(:value AS jsonb)) "
            "ON CONFLICT (key) DO NOTHING"
        ),
        {
            "key": SettingKey.LABELS_LABELLING.value,
            "value": json.dumps(LabellingSettings().model_dump()),
        },
    )
    _seed_label_paper_v2(bind)


def downgrade() -> None:
    bind = op.get_bind()

    # --- prompt: remove the shipped v2 row (re-activating the shipped v1 when v2 was active) ---
    active_rows = _active_label_paper_rows(bind)
    if any(
        version == _V2.version and (str(system), str(user)) == (_V2.system, _V2.user)
        for version, system, user in active_rows
    ):
        op.execute(
            prompt_templates_table.update()
            .where(
                _TASK == LlmTask.LABEL_PAPER,
                _V2.version == _VERSION,
                _V2.system == _SYSTEM,
                _V2.user == _USER,
            )
            .values(active=False)
        )
        v1_exists = bind.execute(
            sa.select(_VERSION).where(
                _TASK == LlmTask.LABEL_PAPER,
                _VERSION == 1,
                _V1.system == _SYSTEM,
                _V1.user == _USER,
            )
        ).first()
        if v1_exists is not None:
            op.execute(
                prompt_templates_table.update()
                .where(
                    _TASK == LlmTask.LABEL_PAPER,
                    _VERSION == 1,
                    _V1.system == _SYSTEM,
                    _V1.user == _USER,
                )
                .values(active=True)
            )
    v2_row = bind.execute(
        sa.select(_SYSTEM, _USER).where(_TASK == LlmTask.LABEL_PAPER, _V2.version == _VERSION)
    ).first()
    if v2_row is not None and (str(v2_row[0]), str(v2_row[1])) == (_V2.system, _V2.user):
        op.execute(
            prompt_templates_table.delete().where(
                _TASK == LlmTask.LABEL_PAPER,
                _V2.version == _VERSION,
                _V2.system == _SYSTEM,
                _V2.user == _USER,
            )
        )

    # --- the labels.labelling setting row ------------------------------------------------------
    bind.execute(
        sa.text("DELETE FROM settings WHERE key = CAST(:key AS setting_key)"),
        {"key": SettingKey.LABELS_LABELLING.value},
    )

    # --- one pool "Labels" holding every label --------------------------------------------------
    op.create_table(
        "label_pools",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("guidance", sa.Text(), nullable=True),
        sa.Column("auto_label", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "max_labels_per_paper", sa.Integer(), nullable=False, server_default=sa.text("5")
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "uq_label_pools_name",
        "label_pools",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    )
    bind.execute(
        sa.text(
            "INSERT INTO label_pools (name, description) "
            "VALUES (:name, :description) "
            "ON CONFLICT DO NOTHING"
        ),
        {
            "name": DOWNGRADE_POOL_NAME,
            "description": "All labels of the library (recreated by the 0022 downgrade).",
        },
    )
    pool_id = bind.execute(
        sa.text("SELECT id FROM label_pools WHERE name = :name"), {"name": DOWNGRADE_POOL_NAME}
    ).scalar_one()

    # --- labels / aliases back to pool scoping --------------------------------------------------
    op.add_column("labels", sa.Column("pool_id", sa.Uuid(), nullable=True))
    bind.execute(sa.text("UPDATE labels SET pool_id = :pool_id"), {"pool_id": str(pool_id)})
    op.alter_column("labels", "pool_id", nullable=False)
    op.create_foreign_key(
        "fk_labels_pool_id_label_pools",
        "labels",
        "label_pools",
        ["pool_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.add_column("label_aliases", sa.Column("pool_id", sa.Uuid(), nullable=True))
    bind.execute(sa.text("UPDATE label_aliases SET pool_id = :pool_id"), {"pool_id": str(pool_id)})
    op.alter_column("label_aliases", "pool_id", nullable=False)
    op.create_foreign_key(
        "fk_label_aliases_pool_id_label_pools",
        "label_aliases",
        "label_pools",
        ["pool_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_index("uq_labels_name", table_name="labels")
    op.drop_index("uq_label_aliases_alias", table_name="label_aliases")
    op.create_index(
        "uq_labels_pool_name",
        "labels",
        ["pool_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("merged_into IS NULL"),
    )
    op.create_index("ix_labels_pool_id", "labels", ["pool_id"])
    op.create_index(
        "uq_label_aliases_pool_alias",
        "label_aliases",
        ["pool_id", sa.text("lower(alias)")],
        unique=True,
    )

    # --- paper_pool_labelings back (from paper_labelings, pool_version 1) ------------------------
    op.create_table(
        "paper_pool_labelings",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column(
            "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "pool_id",
            sa.Uuid(),
            sa.ForeignKey("label_pools.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("pool_version", sa.Integer(), nullable=True),
        sa.Column("stale", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "labelled_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "uq_paper_pool_labelings_paper_pool",
        "paper_pool_labelings",
        ["paper_id", "pool_id"],
        unique=True,
    )
    op.create_index("ix_paper_pool_labelings_pool_id", "paper_pool_labelings", ["pool_id"])
    bind.execute(
        sa.text(
            "INSERT INTO paper_pool_labelings (paper_id, pool_id, model, prompt_version, "
            "pool_version, stale, labelled_at, created_at, updated_at) "
            "SELECT pl.paper_id, :pool_id, pl.model, pl.prompt_version, 1, pl.stale, "
            "pl.labelled_at, pl.created_at, pl.updated_at FROM paper_labelings pl"
        ),
        {"pool_id": str(pool_id)},
    )
    op.drop_index("uq_paper_labelings_paper", table_name="paper_labelings")
    op.drop_table("paper_labelings")
