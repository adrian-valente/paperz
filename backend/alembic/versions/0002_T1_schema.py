"""T1: sprint-1 schema — the tables of design §4 listed in the sprint plan, plus the extra
queue columns T6 needs (``queue_items.not_before`` / ``heartbeat_at`` / ``start_step``,
``papers.last_completed_step``) and ``papers.field_sources``.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26

Notes:
- Postgres enum types are created from ``paperz.models.enums.PG_ENUMS``, whose values are
  imported from the frozen contracts — never duplicated string literals here.
- Tables are declared as ``sqlalchemy.Table`` objects on a metadata carrying the shared
  ``NAMING_CONVENTION``, so constraint names match what the models (and any future
  autogenerate run) expect.
- Seeds: the ``queue_state`` singleton (paused=false, concurrency=1) and the ``settings`` rows
  for ``SettingKey.EXPLORATION_MAX_DEPTH = 2`` and ``SettingKey.QUEUE_CONCURRENCY = 1``.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.domain import SettingKey
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

TIMESTAMPTZ = sa.DateTime(timezone=True)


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

users = sa.Table(
    "users",
    _metadata,
    _id(),
    sa.Column("email", sa.String(320), nullable=False, unique=True),
    sa.Column("password_hash", sa.String(255), nullable=False),
    sa.Column("name", sa.String(255), nullable=False),
    sa.Column(
        "role",
        _enum("user_role"),
        nullable=False,
        server_default=_enum_default("user_role", "member"),
    ),
    *_timestamps(),
)

invites = sa.Table(
    "invites",
    _metadata,
    _id(),
    sa.Column("token", sa.String(64), nullable=False, unique=True),
    sa.Column("email", sa.String(320), nullable=False),
    sa.Column(
        "role",
        _enum("user_role"),
        nullable=False,
        server_default=_enum_default("user_role", "member"),
    ),
    sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
    *_timestamps(),
)

api_tokens = sa.Table(
    "api_tokens",
    _metadata,
    _id(),
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("hash", sa.String(255), nullable=False, unique=True),
    sa.Column("name", sa.String(255), nullable=False),
    sa.Column("last_used_at", TIMESTAMPTZ, nullable=True),
    *_timestamps(),
)

papers = sa.Table(
    "papers",
    _metadata,
    _id(),
    sa.Column("title", sa.Text(), nullable=True),
    sa.Column("abstract", sa.Text(), nullable=True),
    sa.Column("year", sa.Integer(), nullable=True),
    sa.Column("venue", sa.Text(), nullable=True),
    sa.Column("publication_date", sa.Date(), nullable=True),
    # External IDs (normalized per contracts.sources.Identifier); each unique when set.
    sa.Column("doi", sa.String(255), nullable=True),
    sa.Column("arxiv_id", sa.String(64), nullable=True),
    sa.Column("s2_id", sa.String(40), nullable=True),
    sa.Column("pmid", sa.String(16), nullable=True),
    sa.Column("pmcid", sa.String(16), nullable=True),
    sa.Column("citation_key", sa.String(255), nullable=True),
    sa.Column("is_seed", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("min_depth", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("added_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    sa.Column(
        "discovered_from", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column(
        "status",
        _enum("paper_status"),
        nullable=False,
        server_default=_enum_default("paper_status", "queued"),
    ),
    sa.Column(
        "pdf_status",
        _enum("pdf_status"),
        nullable=False,
        server_default=_enum_default("pdf_status", "unknown"),
    ),
    # Provenance per field (design §13.1), e.g. {"abstract": "s2", "venue": "crossref"}.
    sa.Column("field_sources", postgresql.JSONB(), nullable=True),
    # T6: pipeline step the paper last completed (crash recovery, design §6.7).
    sa.Column("last_completed_step", _enum("step_name"), nullable=True),
    *_timestamps(),
    sa.Index("uq_papers_doi", "doi", unique=True, postgresql_where=sa.text("doi IS NOT NULL")),
    sa.Index(
        "uq_papers_arxiv_id",
        "arxiv_id",
        unique=True,
        postgresql_where=sa.text("arxiv_id IS NOT NULL"),
    ),
    sa.Index(
        "uq_papers_s2_id", "s2_id", unique=True, postgresql_where=sa.text("s2_id IS NOT NULL")
    ),
    sa.Index("uq_papers_pmid", "pmid", unique=True, postgresql_where=sa.text("pmid IS NOT NULL")),
    sa.Index(
        "uq_papers_pmcid", "pmcid", unique=True, postgresql_where=sa.text("pmcid IS NOT NULL")
    ),
    sa.Index(
        "uq_papers_citation_key",
        "citation_key",
        unique=True,
        postgresql_where=sa.text("citation_key IS NOT NULL"),
    ),
    # pg_trgm fuzzy title search (design §7).
    sa.Index(
        "ix_papers_title_trgm",
        sa.func.lower(sa.text("title")).label("title_lower"),
        postgresql_using="gin",
        postgresql_ops={"title_lower": "gin_trgm_ops"},
    ),
)

paper_aliases = sa.Table(
    "paper_aliases",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("kind", _enum("id_kind"), nullable=False),
    sa.Column("value", sa.String(255), nullable=False),
    *_timestamps(),
    sa.Index("uq_paper_aliases_kind_value", "kind", "value", unique=True),
    sa.Index("ix_paper_aliases_paper_id", "paper_id"),
)

authors = sa.Table(
    "authors",
    _metadata,
    _id(),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("s2_author_id", sa.String(64), nullable=True),
    sa.Column("orcid", sa.String(19), nullable=True),
    *_timestamps(),
    sa.Index(
        "uq_authors_s2_author_id",
        "s2_author_id",
        unique=True,
        postgresql_where=sa.text("s2_author_id IS NOT NULL"),
    ),
    sa.Index(
        "uq_authors_orcid", "orcid", unique=True, postgresql_where=sa.text("orcid IS NOT NULL")
    ),
)

paper_authors = sa.Table(
    "paper_authors",
    _metadata,
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column(
        "author_id", sa.Uuid(), sa.ForeignKey("authors.id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column("position", sa.Integer(), nullable=False),
    *_timestamps(),
)

artifacts = sa.Table(
    "artifacts",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("kind", _enum("artifact_kind"), nullable=False),
    sa.Column("url", sa.Text(), nullable=True),
    sa.Column("storage_key", sa.String(255), nullable=True),
    sa.Column("sha256", sa.String(64), nullable=True),
    sa.Column("mime", sa.String(127), nullable=True),
    sa.Column("source", _enum("source_name"), nullable=True),
    sa.Column("label", sa.Text(), nullable=True),
    sa.Column(
        "created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    ),
    *_timestamps(),
    sa.Index("ix_artifacts_paper_id", "paper_id"),
)

citations = sa.Table(
    "citations",
    _metadata,
    _id(),
    sa.Column(
        "citing_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "cited_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("raw_reference", sa.Text(), nullable=True),
    sa.Column(
        "sources", sa.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'::text[]")
    ),
    # Left empty in sprint 1 (no GROBID); S2 contexts land here in sprint 2.
    sa.Column(
        "contexts", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
    ),
    *_timestamps(),
    sa.Index(
        "uq_citations_citing_cited",
        "citing_id",
        "cited_id",
        unique=True,
        postgresql_where=sa.text("cited_id IS NOT NULL"),
    ),
    sa.Index("ix_citations_citing_id", "citing_id"),
    sa.Index("ix_citations_cited_id", "cited_id"),
)

exploration_runs = sa.Table(
    "exploration_runs",
    _metadata,
    _id(),
    sa.Column(
        "seed_paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("max_depth", sa.Integer(), nullable=False),
    sa.Column(
        "state",
        _enum("exploration_run_state"),
        nullable=False,
        server_default=_enum_default("exploration_run_state", "active"),
    ),
    sa.Column("counts", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("started_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    *_timestamps(),
    sa.Index("ix_exploration_runs_seed_paper_id", "seed_paper_id"),
)

queue_items = sa.Table(
    "queue_items",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "kind",
        _enum("queue_item_kind"),
        nullable=False,
        server_default=_enum_default("queue_item_kind", "process"),
    ),
    # For kind=reprocess: subset of pipeline steps. NULL = all steps.
    sa.Column("steps", sa.ARRAY(_enum("step_name")), nullable=True),
    sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
    sa.Column(
        "exploration_run_id",
        sa.Uuid(),
        sa.ForeignKey("exploration_runs.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column(
        "state",
        _enum("queue_item_state"),
        nullable=False,
        server_default=_enum_default("queue_item_state", "queued"),
    ),
    sa.Column("current_step", _enum("step_name"), nullable=True),
    sa.Column("start_step", _enum("step_name"), nullable=True),
    sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("last_error", sa.Text(), nullable=True),
    sa.Column(
        "enqueued_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("enqueued_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("started_at", TIMESTAMPTZ, nullable=True),
    sa.Column("finished_at", TIMESTAMPTZ, nullable=True),
    # T6: earliest claim time after a failed step (backoff), and liveness heartbeat.
    sa.Column("not_before", TIMESTAMPTZ, nullable=True),
    sa.Column("heartbeat_at", TIMESTAMPTZ, nullable=True),
    *_timestamps(),
    # At most one non-terminal item per paper (contracts.pipeline.Enqueuer).
    sa.Index(
        "uq_queue_items_open_paper",
        "paper_id",
        unique=True,
        postgresql_where=sa.text("state IN ('queued', 'running', 'parked')"),
    ),
    # Dispatcher claim order (design §6.7): priority DESC, depth ASC, FIFO.
    sa.Index(
        "ix_queue_items_state_priority_depth_enqueued",
        "state",
        sa.text("priority DESC"),
        "depth",
        "enqueued_at",
    ),
    sa.Index("ix_queue_items_exploration_run_id", "exploration_run_id"),
)

queue_state = sa.Table(
    "queue_state",
    _metadata,
    sa.Column("id", sa.Boolean(), primary_key=True, server_default="true"),
    sa.Column("paused", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("concurrency", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("paused_reason", sa.Text(), nullable=True),
    sa.Column(
        "updated_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    ),
    *_timestamps(),
    sa.CheckConstraint("id = true", name="singleton"),
)

step_timings = sa.Table(
    "step_timings",
    _metadata,
    _id(),
    sa.Column(
        "queue_item_id",
        sa.Uuid(),
        sa.ForeignKey("queue_items.id", ondelete="SET NULL"),
        nullable=True,
    ),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("step", _enum("step_name"), nullable=False),
    sa.Column("model", sa.String(255), nullable=True),
    sa.Column("duration_ms", sa.Integer(), nullable=False),
    *_timestamps(),
)

user_paper_state = sa.Table(
    "user_paper_state",
    _metadata,
    sa.Column(
        "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    ),
    sa.Column("starred", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column(
        "read_status",
        _enum("read_status"),
        nullable=False,
        server_default=_enum_default("read_status", "unread"),
    ),
    sa.Column("note_md", sa.Text(), nullable=True),
    *_timestamps(),
)

external_cache = sa.Table(
    "external_cache",
    _metadata,
    sa.Column("key", sa.Text(), primary_key=True),
    sa.Column("response", postgresql.JSONB(), nullable=False),
    sa.Column("fetched_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
    *_timestamps(),
)

rate_limit_buckets = sa.Table(
    "rate_limit_buckets",
    _metadata,
    sa.Column("source", _enum("source_name"), primary_key=True),
    sa.Column("tokens", sa.Double(), nullable=False, server_default="0"),
    sa.Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
)

settings = sa.Table(
    "settings",
    _metadata,
    sa.Column("key", _enum("setting_key"), primary_key=True),
    sa.Column("value", postgresql.JSONB(), nullable=False),
    *_timestamps(),
)

#: Creation order (foreign-key dependencies first); downgrade drops in reverse.
TABLES: list[sa.Table] = [
    users,
    invites,
    api_tokens,
    papers,
    paper_aliases,
    authors,
    paper_authors,
    artifacts,
    citations,
    exploration_runs,
    queue_items,
    queue_state,
    step_timings,
    user_paper_state,
    external_cache,
    rate_limit_buckets,
    settings,
]


def upgrade() -> None:
    bind = op.get_bind()
    for type_name, values in PG_ENUMS.items():
        literals = ", ".join(repr(value) for value in values)
        op.execute(f"CREATE TYPE {type_name} AS ENUM ({literals})")
    for table in TABLES:
        table.create(bind, checkfirst=True)

    # Seed: queue_state singleton (design §6.7: concurrency 1, not paused).
    op.execute(
        "INSERT INTO queue_state (id, paused, concurrency) VALUES (true, false, 1) "
        "ON CONFLICT (id) DO NOTHING"
    )
    # Seed: runtime settings (contracts.domain.SettingKey).
    op.execute(
        "INSERT INTO settings (key, value) VALUES "
        f"('{SettingKey.EXPLORATION_MAX_DEPTH.value}'::setting_key, '2'::jsonb), "
        f"('{SettingKey.QUEUE_CONCURRENCY.value}'::setting_key, '1'::jsonb) "
        "ON CONFLICT (key) DO NOTHING"
    )


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
    for type_name in PG_ENUMS:
        op.execute(f"DROP TYPE IF EXISTS {type_name}")
