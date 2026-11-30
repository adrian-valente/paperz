"""T29: sprint-3 schema 0012 — labels and live review pages (design §4.5, §6.5c, §6.8, §9.5;
planning/2026-11-30-sprint-3.md).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-30

Adds (new model modules ``paperz.models.labels`` / ``paperz.models.reviews``):

- ``label_pools`` (name, description, guidance, ``max_labels_per_paper`` default 5, ``version``,
  ``archived_at``); unique on ``lower(name)`` among non-archived pools (partial index).
- ``labels`` (pool, name, description, ``embedding vector(1024)`` + ``embedding_model`` with an
  HNSW index using ``vector_cosine_ops``, ``merged_into`` self-FK ``SET NULL``, ``created_by``,
  ``created_from_paper_id``); unique on ``(pool_id, lower(name))`` among non-merged labels
  (partial index), so a merge frees the merged label's name.
- ``label_aliases`` (label, pool, alias); unique per pool on ``lower(alias)`` — ``pool_id`` is
  stored on the alias row so the index needs no join.
- ``paper_labels`` (paper, label, ``source`` llm|human, ``rejected``, confidence, rationale, model,
  ``prompt_version``); unique per ``(paper_id, label_id, source)``, so one ``llm`` and one
  ``human`` row coexist per (paper, label) and a human removal is a
  ``source = human, rejected = true`` row (design §3 "human overrides win"); indexes on
  ``label_id`` (label pages) and ``paper_id`` (paper page).
- ``paper_pool_labelings`` (paper, pool, model, ``prompt_version`` incl. basis, ``pool_version``,
  ``stale``, ``labelled_at``); unique per ``(paper_id, pool_id)`` — the record that makes a
  labelling current even when it produced no label.
- ``review_pages`` (``label_id`` PK + FK CASCADE, ``content_md``, ``updated_by_user_id`` FK
  users ``SET NULL``, ``updated_by_llm``, ``last_built_at``, ``built_through`` watermark,
  ``last_full_build_at``, ``papers_at_full_build``, ``needs_full_rebuild``).
- ``review_page_revisions`` (label FK CASCADE, ``content_md``, ``author`` llm|user, ``user_id`` FK
  users ``SET NULL``, ``trigger``, ``model``, ``created_at``) — every save, human or LLM.
- ``review_build_runs`` (trigger, started_at, finished_at, labels_built, labels_failed, cost_usd,
  error) — **no FK to labels**: one run covers many labels.
- Additive: ``queue_items.analysis_substeps`` (``analysis_substep[]``, nullable; NULL = all
  sub-steps — the labelling backfill enqueues ``[label]`` only) and the ``llm_usage.label_id`` FK
  to ``labels`` (``SET NULL``) plus its index; the column itself was reserved by 0007.

PG enums: the seven new types (``label_created_by``, ``paper_label_source``, ``review_author``,
``review_trigger``, ``review_build_mode``, ``review_build_state``, ``analysis_substep``) are built
from the frozen contracts via ``PG_ENUMS`` like 0002 does. On a fresh database 0002 already created
them (it reads ``PG_ENUMS`` at run time), so this migration re-creates them only when missing
(a guarded ``DO`` block), which is what makes the upgrade work on databases migrated before T29
(e.g. the live instance at 0011). ``llm_task`` and ``setting_key`` already exist there but lack the
sprint-3 members (T28 extended the contracts after they were created): 0012 adds the missing
values with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` inside an **autocommit block**, because a
value added by ``ALTER TYPE`` cannot be used before its transaction commits ("unsafe use of new
value") — the approach 0007 used for its new setting keys. Only then does it seed.

Seeds:
- ``settings`` rows ``reviews.schedule`` = ``ReviewSchedule().model_dump()``,
  ``labels.dedup`` = ``LabelDedupThresholds().model_dump()``, ``labels.top_k`` =
  ``DEFAULT_LABELS_TOP_K``, each with ``ON CONFLICT DO NOTHING`` (a user's own value is never
  overwritten).
- ``llm.models`` is **merged**: every chat task missing from the stored JSON gets the default chat
  model and ``embed`` the embedding model; existing entries are never overwritten (the user may
  have changed models). On a fresh database 0007 already seeded every current ``LlmTask`` member,
  so the merge is a no-op there; on the live database (at 0011) it adds the five sprint-3 tasks.

Notes:
- Tables are declared as ``sqlalchemy.Table`` objects on a metadata carrying the shared
  ``NAMING_CONVENTION``, so constraint names match the models (and any future autogenerate).
- Downgrade drops what 0012 created (tables, the queue column, the ``llm_usage`` FK/index, the
  seeded settings rows where still seeded, the seven new enum types). The ``llm_task`` /
  ``setting_key`` **values** added by ``ALTER TYPE`` cannot be removed (PostgreSQL has no
  ``ALTER TYPE ... DROP VALUE``) and are left in place, as are the sprint-3 keys merged into
  ``llm.models``: on fresh databases 0007 seeded them itself, so removing them here would corrupt
  0007's "delete only where still seeded" downgrade rule. They are inert at 0011.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.labels import (
    DEFAULT_LABELS_TOP_K,
    DEFAULT_MAX_LABELS_PER_PAPER,
    LabelDedupThresholds,
    ReviewSchedule,
)
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL, EMBEDDING_DIM
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub definitions of the pre-existing tables this migration references, so the foreign keys
# resolve when the new tables are created. They are never created from this metadata (only the
# tables in ``TABLES`` below are), they just provide the referent column for the DDL.
for _existing_table in ("papers", "users"):
    sa.Table(_existing_table, _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: The sprint-3 enum types (0002 creates them on fresh databases; here for pre-T29 databases).
NEW_ENUM_TYPES = (
    "label_created_by",
    "paper_label_source",
    "review_author",
    "review_trigger",
    "review_build_mode",
    "review_build_state",
    "analysis_substep",
)

#: The pre-existing enum types that gain sprint-3 values (T28 extended the contracts).
EXTENDED_ENUM_TYPES = ("llm_task", "setting_key")


def _enum(name: str) -> postgresql.ENUM:
    """Reference to a PG enum type created in ``upgrade()`` (create_type=False)."""
    return postgresql.ENUM(*PG_ENUMS[name], name=name, create_type=False)


def _enum_default(enum_name: str, value: str) -> sa.TextClause:
    return sa.text(f"'{value}'::{enum_name}")


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid())


def _timestamps() -> tuple[sa.Column, sa.Column]:
    return (
        sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    )


# --- tables, in foreign-key dependency order -------------------------------------

label_pools = sa.Table(
    "label_pools",
    _metadata,
    _id(),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    # Free-form guidance rendered into the label_paper prompt (design §6.5c).
    sa.Column("guidance", sa.Text(), nullable=True),
    sa.Column(
        "max_labels_per_paper",
        sa.Integer(),
        nullable=False,
        server_default=str(DEFAULT_MAX_LABELS_PER_PAPER),
    ),
    # Bumped whenever description/guidance changes (T33); stored on paper_pool_labelings.
    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("archived_at", TIMESTAMPTZ, nullable=True),
    *_timestamps(),
    # Unique among non-archived pools, case-insensitively: archiving frees the name.
    sa.Index(
        "uq_label_pools_name",
        sa.func.lower(sa.text("name")).label("name_lower"),
        unique=True,
        postgresql_where=sa.text("archived_at IS NULL"),
    ),
)

labels = sa.Table(
    "labels",
    _metadata,
    _id(),
    sa.Column(
        "pool_id", sa.Uuid(), sa.ForeignKey("label_pools.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True),
    sa.Column("embedding_model", sa.Text(), nullable=True),
    # Set by a merge: this label was merged into the target (its name becomes free again).
    sa.Column(
        "merged_into", sa.Uuid(), sa.ForeignKey("labels.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("created_by", _enum("label_created_by"), nullable=False),
    sa.Column(
        "created_from_paper_id",
        sa.Uuid(),
        sa.ForeignKey("papers.id", ondelete="SET NULL"),
        nullable=True,
    ),
    *_timestamps(),
    # Unique per (pool, lower(name)) among non-merged labels (partial index).
    sa.Index(
        "uq_labels_pool_name",
        "pool_id",
        sa.func.lower(sa.text("name")).label("name_lower"),
        unique=True,
        postgresql_where=sa.text("merged_into IS NULL"),
    ),
    sa.Index("ix_labels_pool_id", "pool_id"),
    sa.Index("ix_labels_merged_into", "merged_into"),
    sa.Index(
        "ix_labels_embedding",
        "embedding",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    ),
)

label_aliases = sa.Table(
    "label_aliases",
    _metadata,
    _id(),
    sa.Column(
        "label_id", sa.Uuid(), sa.ForeignKey("labels.id", ondelete="CASCADE"), nullable=False
    ),
    # Stored on the alias row so the per-pool unique index needs no join.
    sa.Column(
        "pool_id", sa.Uuid(), sa.ForeignKey("label_pools.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("alias", sa.Text(), nullable=False),
    *_timestamps(),
    sa.Index(
        "uq_label_aliases_pool_alias",
        "pool_id",
        sa.func.lower(sa.text("alias")).label("alias_lower"),
        unique=True,
    ),
    sa.Index("ix_label_aliases_label_id", "label_id"),
)

paper_labels = sa.Table(
    "paper_labels",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "label_id", sa.Uuid(), sa.ForeignKey("labels.id", ondelete="CASCADE"), nullable=False
    ),
    # ``source`` is part of the uniqueness key: one llm and one human row per (paper, label);
    # a human removal is a (source=human, rejected=true) row and the LLM never re-adds it.
    sa.Column(
        "source",
        _enum("paper_label_source"),
        nullable=False,
        server_default=_enum_default("paper_label_source", "llm"),
    ),
    sa.Column("rejected", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("confidence", sa.Double(), nullable=True),
    sa.Column("rationale", sa.Text(), nullable=True),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    *_timestamps(),
    sa.Index("uq_paper_labels_paper_label_source", "paper_id", "label_id", "source", unique=True),
    # Label pages list a label's papers; the paper page lists a paper's labels.
    sa.Index("ix_paper_labels_label_id", "label_id"),
    sa.Index("ix_paper_labels_paper_id", "paper_id"),
)

paper_pool_labelings = sa.Table(
    "paper_pool_labelings",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "pool_id", sa.Uuid(), sa.ForeignKey("label_pools.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("model", sa.Text(), nullable=True),
    # Composite prompt version incl. the basis (|basis=full_text / |basis=abstract).
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("pool_version", sa.Integer(), nullable=True),
    sa.Column("stale", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("labelled_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    *_timestamps(),
    # One row per (paper, pool): the record that makes a labelling current even when it
    # produced no label.
    sa.Index("uq_paper_pool_labelings_paper_pool", "paper_id", "pool_id", unique=True),
    sa.Index("ix_paper_pool_labelings_pool_id", "pool_id"),
)

review_pages = sa.Table(
    "review_pages",
    _metadata,
    sa.Column(
        "label_id",
        sa.Uuid(),
        sa.ForeignKey("labels.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("content_md", sa.Text(), nullable=False, server_default=sa.text("''")),
    sa.Column(
        "updated_by_user_id",
        sa.Uuid(),
        sa.ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column("updated_by_llm", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("last_built_at", TIMESTAMPTZ, nullable=True),
    # Watermark: papers labelled before this are covered by the current page.
    sa.Column("built_through", TIMESTAMPTZ, nullable=True),
    sa.Column("last_full_build_at", TIMESTAMPTZ, nullable=True),
    sa.Column("papers_at_full_build", sa.Integer(), nullable=True),
    sa.Column("needs_full_rebuild", sa.Boolean(), nullable=False, server_default="false"),
    *_timestamps(),
)

review_page_revisions = sa.Table(
    "review_page_revisions",
    _metadata,
    _id(),
    sa.Column(
        "label_id", sa.Uuid(), sa.ForeignKey("labels.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("content_md", sa.Text(), nullable=False),
    sa.Column("author", _enum("review_author"), nullable=False),
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    sa.Column("trigger", _enum("review_trigger"), nullable=False),
    sa.Column("model", sa.Text(), nullable=True),
    # Immutable rows: only created_at, like llm_cache.
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Index("ix_review_page_revisions_label_created", "label_id", "created_at"),
)

review_build_runs = sa.Table(
    "review_build_runs",
    _metadata,
    _id(),
    sa.Column("trigger", _enum("review_trigger"), nullable=False),
    sa.Column("started_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("finished_at", TIMESTAMPTZ, nullable=True),
    sa.Column("labels_built", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("labels_failed", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
    sa.Column("error", sa.Text(), nullable=True),
    *_timestamps(),
    # No FK to labels: one run covers many labels.
    sa.Index("ix_review_build_runs_started_at", "started_at"),
)

#: Creation order (foreign-key dependencies first); downgrade drops in reverse.
TABLES: list[sa.Table] = [
    label_pools,
    labels,
    label_aliases,
    paper_labels,
    paper_pool_labelings,
    review_pages,
    review_page_revisions,
    review_build_runs,
]


def _create_enum_type(type_name: str) -> None:
    """Create a PG enum type only when missing (PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``).

    A guarded ``DO`` block works both online and offline and inside a transaction, so the
    upgrade is safe on fresh databases (where 0002 already created the type from the live
    ``PG_ENUMS``) and on databases migrated before T29.
    """
    values = ", ".join(repr(value) for value in PG_ENUMS[type_name])
    op.execute(
        f"DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
        f"WHERE n.nspname = 'public' AND t.typname = '{type_name}') THEN "
        f"CREATE TYPE {type_name} AS ENUM ({values}); "
        f"END IF; END $$;"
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
    """Add the sprint-3 ``llm_task`` / ``setting_key`` values if the database was migrated before
    T28 extended the contracts (e.g. the live instance at 0011).

    A value added by ``ALTER TYPE ... ADD VALUE`` cannot be used before its transaction
    commits ("unsafe use of new value"), so the ALTERs run in an autocommit block; the seed
    INSERTs after it then run in a fresh transaction where the values are visible. On databases
    migrated with post-T28 code the values already exist and this is a no-op.
    """
    context = op.get_context()
    if context.as_sql:  # offline mode: just emit the ALTERs (IF NOT EXISTS)
        for type_name in EXTENDED_ENUM_TYPES:
            for value in PG_ENUMS[type_name]:
                op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")
        return
    bind = op.get_bind()
    missing: list[tuple[str, str]] = []
    for type_name in EXTENDED_ENUM_TYPES:
        existing = _existing_enum_values(bind, type_name)
        missing.extend((type_name, value) for value in PG_ENUMS[type_name] if value not in existing)
    if not missing:
        return
    with context.autocommit_block():
        for type_name, value in missing:
            op.execute(f"ALTER TYPE {type_name} ADD VALUE IF NOT EXISTS '{value}'")


def _settings_seeds() -> dict[str, str]:
    """The sprint-3 ``settings`` rows seeded by this migration, as JSON strings (shapes in
    :mod:`paperz.contracts.labels`)."""
    return {
        SettingKey.REVIEWS_SCHEDULE.value: json.dumps(ReviewSchedule().model_dump()),
        SettingKey.LABELS_DEDUP.value: json.dumps(LabelDedupThresholds().model_dump()),
        SettingKey.LABELS_TOP_K.value: json.dumps(DEFAULT_LABELS_TOP_K),
    }


def _default_llm_models() -> dict[str, str]:
    """``{LlmTask value: model id}``: every chat task gets the default chat model, ``embed`` the
    embedding model (sprint-3 decision: mistral-large-4 for every new LLM task)."""
    models = {task.value: DEFAULT_LLM_MODEL for task in LlmTask if task is not LlmTask.EMBED}
    models[LlmTask.EMBED.value] = DEFAULT_EMBED_MODEL
    return models


def _merge_llm_models(bind: sa.engine.Connection) -> None:
    """Add the missing task->model entries to the stored ``llm.models`` JSON, never overwriting an
    existing entry (the user may have changed models). No-op when nothing is missing (fresh
    databases, where 0007 already seeded every current task)."""
    defaults = _default_llm_models()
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
            {"value": json.dumps(defaults)},
        )
        return
    current = dict(row[0]) if row[0] is not None else {}
    merged = {**defaults, **current}
    if merged != current:
        bind.execute(
            sa.text(
                "UPDATE settings SET value = CAST(:value AS jsonb), updated_at = now() "
                "WHERE key = CAST('llm.models' AS setting_key)"
            ),
            {"value": json.dumps(merged)},
        )


def upgrade() -> None:
    bind = op.get_bind()
    # Sprint-3 enum types. On fresh databases 0002 already created them from the live PG_ENUMS;
    # the guard makes this a no-op there and creates them on databases migrated before T29.
    for type_name in NEW_ENUM_TYPES:
        _create_enum_type(type_name)
    # Sprint-3 values of the pre-existing llm_task / setting_key types (autocommit block, so the
    # seeds below can use them in this transaction).
    _ensure_enum_values()

    for table in TABLES:
        table.create(bind, checkfirst=True)

    # Additive: queue_items.analysis_substeps (NULL = all analysis sub-steps).
    op.add_column(
        "queue_items",
        sa.Column("analysis_substeps", sa.ARRAY(_enum("analysis_substep")), nullable=True),
    )
    # Additive: llm_usage.label_id gets its FK to labels (SET NULL) and an index; the column
    # itself was reserved by 0007.
    op.create_index("ix_llm_usage_label_id", "llm_usage", ["label_id"], unique=False)
    op.create_foreign_key(
        "fk_llm_usage_label_id_labels",
        "llm_usage",
        "labels",
        ["label_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Seed: sprint-3 runtime settings. ON CONFLICT DO NOTHING: a user's own value is never
    # overwritten.
    for key, value in _settings_seeds().items():
        bind.execute(
            sa.text(
                "INSERT INTO settings (key, value) "
                "VALUES (CAST(:key AS setting_key), CAST(:value AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"key": key, "value": value},
        )
    # Seed: merge the new chat tasks into the stored llm.models JSON (existing entries win).
    _merge_llm_models(bind)


def downgrade() -> None:
    bind = op.get_bind()
    # Undo the seeds only where the value is still the seeded one (0006/0007's rule: never a
    # user's own value).
    for key, value in _settings_seeds().items():
        bind.execute(
            sa.text(
                "DELETE FROM settings "
                "WHERE key = CAST(:key AS setting_key) AND value = CAST(:value AS jsonb)"
            ),
            {"key": key, "value": value},
        )
    # NOTE: the llm_task / setting_key values added by ALTER TYPE and the sprint-3 task keys
    # merged into llm.models are NOT removed — enum values cannot be dropped, and on fresh
    # databases 0007 seeded them itself (removing them would break 0007's downgrade rule). They
    # are inert at 0011.
    op.drop_index("ix_llm_usage_label_id", table_name="llm_usage")
    op.drop_constraint("fk_llm_usage_label_id_labels", "llm_usage", type_="foreignkey")
    op.drop_column("queue_items", "analysis_substeps")
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
    for type_name in NEW_ENUM_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {type_name}")
