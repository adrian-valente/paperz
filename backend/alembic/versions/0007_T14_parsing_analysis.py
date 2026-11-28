"""T14: sprint-2 schema 0007 — parsing and analysis tables (design §4.2-§4.4, §4.6, §6.4-§6.5).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28

Adds (new model modules ``paperz.models.analysis`` / ``paperz.models.llm``):

- Full text (design §4.2): ``paper_texts``, ``paper_sections`` (``section_kind`` enum),
  ``chunks`` with ``embedding vector(1024)`` (HNSW, ``vector_cosine_ops``), ``embedding_model``
  and a GIN-indexed ``tsv`` tsvector; ``papers.embedding`` + ``papers.embedding_model`` with an
  HNSW index (additive ALTER on ``papers``).
- Taxonomies (design §4.3/§4.4): ``paper_types``, ``citation_types`` — versioned, unique per
  ``(key, version)``, at most one active row per key (partial unique index). Default rows are
  seeded by T17 (migration 0008), **not** here.
- LLM outputs: ``paper_classifications``, ``citation_classifications`` (``source`` in the
  uniqueness key, so one ``llm`` and one ``human`` row coexist per paper / per (citation, type);
  human rows are never overwritten — design §3), ``summaries`` (versioned per paper), all with
  ``stale``, ``model``, ``prompt_version``, the taxonomy version used and ``created_at``.
- LLM ops (design §4.6/§12): ``prompt_templates`` (versioned, one active per task),
  ``llm_cache`` (key = hash of task+model+prompt_version+input_hash) and ``llm_usage``.
- New PG enum types ``section_kind``, ``classification_source``, ``llm_task``, built from the
  frozen contracts via ``PG_ENUMS`` like 0002 does. On a fresh database 0002 already created
  them (it reads ``PG_ENUMS`` at run time), so this migration re-creates them only when missing
  (a guarded ``DO`` block — PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``), which is what
  makes the upgrade work on databases migrated before T14 (the live instance). ``setting_key``
  may likewise lack the sprint-2 keys there; they are added with ``ALTER TYPE ... ADD VALUE IF
  NOT EXISTS`` inside an autocommit block, because a value added by ``ALTER TYPE`` cannot be
  used before its transaction commits ("unsafe use of new value").
- Seeds (settings only — taxonomy/prompt rows belong to T17/0008): ``llm.models`` maps every
  chat task to ``DEFAULT_LLM_MODEL`` and ``embed`` to ``DEFAULT_EMBED_MODEL``,
  ``llm.max_parallel = 4``, ``llm.requests_per_s = 1.0``, ``llm.prices = {}``, each with
  ``ON CONFLICT DO NOTHING`` so a user's own value is never overwritten. The downgrade deletes
  them only where the value is still the seeded one (same rule as 0006).

Notes:
- Tables are declared as ``sqlalchemy.Table`` objects on a metadata carrying the shared
  ``NAMING_CONVENTION``, so constraint names match the models (and any future autogenerate).
- Artifact candidates need no extra table: T20's regex hits are ``artifacts`` rows with
  ``source = regex_extracted`` and T21b's LLM verdicts are ``artifacts`` rows with
  ``source = llm_extracted`` (see the ``Artifact`` docstring in ``paperz.models.papers``).
- Reversible: downgrade drops the new tables, the ``papers`` columns/index, the seeded settings
  rows (only where still seeded) and the new enum types.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL, EMBEDDING_DIM
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub definitions of the pre-existing tables this migration references, so the foreign keys
# resolve when the new tables are created. They are never created from this metadata (only the
# tables in ``TABLES`` below are), they just provide the referent column for the DDL.
for _existing_table in ("papers", "users", "citations"):
    sa.Table(_existing_table, _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: The sprint-2 enum types (0002 creates them on fresh databases; here for pre-T14 databases).
NEW_ENUM_TYPES = ("section_kind", "classification_source", "llm_task")

#: The sprint-2 ``setting_key`` values (T13 added them to the contract enum).
NEW_SETTING_KEYS = (
    SettingKey.LLM_MODELS,
    SettingKey.LLM_MAX_PARALLEL,
    SettingKey.LLM_REQUESTS_PER_S,
    SettingKey.LLM_PRICES,
)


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

paper_texts = sa.Table(
    "paper_texts",
    _metadata,
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    ),
    # Raw GROBID TEI lives in the blob store under this key.
    sa.Column("tei_storage_key", sa.Text(), nullable=True),
    sa.Column("parsed_at", TIMESTAMPTZ, nullable=True),
    sa.Column("grobid_version", sa.Text(), nullable=True),
    *_timestamps(),
)

paper_sections = sa.Table(
    "paper_sections",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("ordinal", sa.Integer(), nullable=False),
    sa.Column("kind", _enum("section_kind"), nullable=False),
    sa.Column("heading", sa.Text(), nullable=True),
    sa.Column("number", sa.Text(), nullable=True),
    sa.Column("text", sa.Text(), nullable=False),
    sa.Column("page_from", sa.Integer(), nullable=True),
    sa.Column("page_to", sa.Integer(), nullable=True),
    *_timestamps(),
    sa.Index("uq_paper_sections_paper_ordinal", "paper_id", "ordinal", unique=True),
    sa.Index("ix_paper_sections_paper_kind", "paper_id", "kind"),
)

chunks = sa.Table(
    "chunks",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "section_id",
        sa.Uuid(),
        sa.ForeignKey("paper_sections.id", ondelete="CASCADE"),
        nullable=True,
    ),
    sa.Column("ordinal", sa.Integer(), nullable=False),
    sa.Column("text", sa.Text(), nullable=False),
    sa.Column("page_from", sa.Integer(), nullable=True),
    sa.Column("page_to", sa.Integer(), nullable=True),
    sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True),
    sa.Column("embedding_model", sa.Text(), nullable=True),
    # Full-text search vector, maintained by SQL (to_tsvector) with a GIN index.
    sa.Column("tsv", postgresql.TSVECTOR(), nullable=True),
    *_timestamps(),
    sa.Index("uq_chunks_paper_ordinal", "paper_id", "ordinal", unique=True),
    sa.Index("ix_chunks_section_id", "section_id"),
    sa.Index(
        "ix_chunks_embedding",
        "embedding",
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    ),
    sa.Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
)

paper_types = sa.Table(
    "paper_types",
    _metadata,
    _id(),
    sa.Column("key", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    # JSON schema object of the type-directed summary.
    sa.Column("summary_schema", postgresql.JSONB(), nullable=True),
    sa.Column("summary_instructions", sa.Text(), nullable=True),
    sa.Column(
        "secondary_fields",
        sa.ARRAY(sa.Text()),
        nullable=False,
        server_default=sa.text("'{}'::text[]"),
    ),
    sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    *_timestamps(),
    sa.Index("uq_paper_types_key_version", "key", "version", unique=True),
    sa.Index("uq_paper_types_active_key", "key", unique=True, postgresql_where=sa.text("active")),
)

citation_types = sa.Table(
    "citation_types",
    _metadata,
    _id(),
    sa.Column("key", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("description", sa.Text(), nullable=True),
    sa.Column("prompt_hint", sa.Text(), nullable=True),
    sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    *_timestamps(),
    sa.Index("uq_citation_types_key_version", "key", "version", unique=True),
    sa.Index(
        "uq_citation_types_active_key", "key", unique=True, postgresql_where=sa.text("active")
    ),
)

paper_classifications = sa.Table(
    "paper_classifications",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "primary_type_id",
        sa.Uuid(),
        sa.ForeignKey("paper_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column(
        "secondary_type_ids",
        postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
        nullable=False,
        server_default=sa.text("'{}'::uuid[]"),
    ),
    sa.Column("confidence", sa.Double(), nullable=True),
    sa.Column("rationale", sa.Text(), nullable=True),
    # ``source`` is part of the uniqueness key: one llm row and one human row per paper (design §3).
    sa.Column(
        "source",
        _enum("classification_source"),
        nullable=False,
        server_default=_enum_default("classification_source", "llm"),
    ),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("paper_type_version", sa.Integer(), nullable=True),
    sa.Column("stale", sa.Boolean(), nullable=False, server_default="false"),
    *_timestamps(),
    sa.Index("uq_paper_classifications_paper_source", "paper_id", "source", unique=True),
    sa.Index("ix_paper_classifications_primary_type_id", "primary_type_id"),
)

citation_classifications = sa.Table(
    "citation_classifications",
    _metadata,
    _id(),
    sa.Column(
        "citation_id", sa.Uuid(), sa.ForeignKey("citations.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "citation_type_id",
        sa.Uuid(),
        sa.ForeignKey("citation_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("confidence", sa.Double(), nullable=True),
    sa.Column("rationale", sa.Text(), nullable=True),
    # Same human-override representation: unique per (citation, type, source).
    sa.Column(
        "source",
        _enum("classification_source"),
        nullable=False,
        server_default=_enum_default("classification_source", "llm"),
    ),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("citation_type_version", sa.Integer(), nullable=True),
    sa.Column("stale", sa.Boolean(), nullable=False, server_default="false"),
    *_timestamps(),
    sa.Index(
        "uq_citation_classifications_citation_type_source",
        "citation_id",
        "citation_type_id",
        "source",
        unique=True,
    ),
    sa.Index("ix_citation_classifications_citation_type_id", "citation_type_id"),
)

summaries = sa.Table(
    "summaries",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    # The summary's own version (re-summarizing inserts a new row); unique per (paper, version).
    sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    sa.Column(
        "primary_type_id",
        sa.Uuid(),
        sa.ForeignKey("paper_types.id", ondelete="RESTRICT"),
        nullable=False,
    ),
    sa.Column("content", postgresql.JSONB(), nullable=False),
    sa.Column("tldr", sa.Text(), nullable=True),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("paper_type_version", sa.Integer(), nullable=True),
    sa.Column("stale", sa.Boolean(), nullable=False, server_default="false"),
    *_timestamps(),
    sa.Index("uq_summaries_paper_version", "paper_id", "version", unique=True),
)

prompt_templates = sa.Table(
    "prompt_templates",
    _metadata,
    _id(),
    sa.Column("task", _enum("llm_task"), nullable=False),
    sa.Column("version", sa.Integer(), nullable=False),
    sa.Column("system", sa.Text(), nullable=False),
    sa.Column("user", sa.Text(), nullable=False),
    sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
    sa.Column(
        "created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    ),
    *_timestamps(),
    sa.Index("uq_prompt_templates_task_version", "task", "version", unique=True),
    sa.Index(
        "uq_prompt_templates_active_task", "task", unique=True, postgresql_where=sa.text("active")
    ),
)

llm_cache = sa.Table(
    "llm_cache",
    _metadata,
    # key = hash of (task, model, prompt_version, input_hash); secrets never enter the key.
    sa.Column("key", sa.Text(), primary_key=True),
    sa.Column("task", _enum("llm_task"), nullable=False),
    sa.Column("model", sa.Text(), nullable=False),
    sa.Column("prompt_version", sa.Text(), nullable=False),
    sa.Column("output", postgresql.JSONB(), nullable=False),
    sa.Column("input_tokens", sa.Integer(), nullable=False),
    sa.Column("output_tokens", sa.Integer(), nullable=False),
    sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
)

llm_usage = sa.Table(
    "llm_usage",
    _metadata,
    _id(),
    sa.Column("task", _enum("llm_task"), nullable=False),
    sa.Column("model", sa.Text(), nullable=False),
    sa.Column("input_tokens", sa.Integer(), nullable=False),
    sa.Column("output_tokens", sa.Integer(), nullable=False),
    sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
    sa.Column("cached", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    ),
    # Reserved for sprint-3 labels; deliberately no FK yet.
    sa.Column("label_id", postgresql.UUID(as_uuid=True), nullable=True),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Index("ix_llm_usage_created_at", "created_at"),
    sa.Index("ix_llm_usage_task_created_at", "task", "created_at"),
    sa.Index("ix_llm_usage_paper_id", "paper_id"),
)

#: Creation order (foreign-key dependencies first); downgrade drops in reverse.
TABLES: list[sa.Table] = [
    paper_texts,
    paper_sections,
    chunks,
    paper_types,
    citation_types,
    paper_classifications,
    citation_classifications,
    summaries,
    prompt_templates,
    llm_cache,
    llm_usage,
]


def _settings_seeds() -> dict[SettingKey, str]:
    """The sprint-2 ``settings`` rows seeded by this migration, as JSON strings.

    ``llm.models`` maps every chat task to the sprint-2 default model and ``embed`` to the
    embedding model (sprint-2 decision: mistral-large-4 for every LLM task).
    """
    llm_models = {task.value: DEFAULT_LLM_MODEL for task in LlmTask if task != LlmTask.EMBED}
    llm_models[LlmTask.EMBED.value] = DEFAULT_EMBED_MODEL
    return {
        SettingKey.LLM_MODELS: json.dumps(llm_models),
        SettingKey.LLM_MAX_PARALLEL: "4",
        SettingKey.LLM_REQUESTS_PER_S: "1.0",
        SettingKey.LLM_PRICES: "{}",
    }


def _ensure_setting_key_values() -> None:
    """Add the sprint-2 ``setting_key`` values if the database was migrated before T13.

    A value added by ``ALTER TYPE ... ADD VALUE`` cannot be used before its transaction
    commits ("unsafe use of new value"), so the ALTERs run in an autocommit block; the
    seed INSERTs after it then run in a fresh transaction where the values are visible.
    On databases migrated with post-T13 code the values already exist and this is a no-op.
    """
    context = op.get_context()
    if context.as_sql:  # offline mode: just emit the ALTERs (IF NOT EXISTS)
        for key in NEW_SETTING_KEYS:
            op.execute(f"ALTER TYPE setting_key ADD VALUE IF NOT EXISTS '{key.value}'")
        return
    bind = op.get_bind()
    existing = set(
        bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = 'setting_key'"
            )
        ).scalars()
    )
    missing = [key for key in NEW_SETTING_KEYS if key.value not in existing]
    if not missing:
        return
    with context.autocommit_block():
        for key in missing:
            op.execute(f"ALTER TYPE setting_key ADD VALUE IF NOT EXISTS '{key.value}'")


def _create_enum_type(type_name: str) -> None:
    """Create a PG enum type only when missing (PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``).

    A guarded ``DO`` block works both online and offline and inside a transaction, so the
    upgrade is safe on fresh databases (where 0002 already created the type from the live
    ``PG_ENUMS``) and on databases migrated before T14.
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
    bind = op.get_bind()
    # Sprint-2 enum types. On fresh databases 0002 already created them from the live PG_ENUMS;
    # the guard makes this a no-op there and creates them on databases migrated before T14.
    for type_name in NEW_ENUM_TYPES:
        _create_enum_type(type_name)
    _ensure_setting_key_values()

    # Additive columns on papers (design §4.1 embedding) + HNSW index.
    op.add_column("papers", sa.Column("embedding", Vector(EMBEDDING_DIM), nullable=True))
    op.add_column("papers", sa.Column("embedding_model", sa.Text(), nullable=True))
    op.create_index(
        "ix_papers_embedding",
        "papers",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    for table in TABLES:
        table.create(bind, checkfirst=True)

    # Seed: sprint-2 runtime settings (LLM models per task, parallelism, rate limit, prices).
    # ON CONFLICT DO NOTHING: a user's own value is never overwritten.
    for key, value in _settings_seeds().items():
        bind.execute(
            sa.text(
                "INSERT INTO settings (key, value) "
                "VALUES (CAST(:key AS setting_key), CAST(:value AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"key": key.value, "value": value},
        )


def downgrade() -> None:
    bind = op.get_bind()
    # Undo the seeds only where the value is still the seeded one (0006's rule: never a user's
    # own value).
    for key, value in _settings_seeds().items():
        bind.execute(
            sa.text(
                "DELETE FROM settings "
                "WHERE key = CAST(:key AS setting_key) AND value = CAST(:value AS jsonb)"
            ),
            {"key": key.value, "value": value},
        )
    op.drop_index("ix_papers_embedding", table_name="papers")
    op.drop_column("papers", "embedding_model")
    op.drop_column("papers", "embedding")
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
    for type_name in NEW_ENUM_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {type_name}")
