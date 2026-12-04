"""T40: sprint-4 schema 0016 — annotations and the trigger-maintained paper search index (design
§4.6, §7, §9.3; planning/2026-12-04-sprint-4.md).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-04

Adds:

- The ``annotation_color`` PG enum (values from ``paperz.contracts.annotations.AnnotationColor``
  via ``PG_ENUMS``, like every other type). On a fresh database 0002 already created it (it reads
  ``PG_ENUMS`` at run time), so this migration re-creates it only when missing (a guarded ``DO``
  block), which is what makes the upgrade work on databases migrated before T40 (e.g. the live
  instance at 0015).
- ``annotations`` (design §4.6): ``id``, ``paper_id`` FK papers CASCADE, ``artifact_id`` FK
  artifacts CASCADE, ``user_id`` FK users CASCADE (NOT NULL — every annotation has an author),
  ``page`` int ≥ 1 (CHECK), ``rects`` jsonb (CHECK: a non-empty JSON array of NormalizedRect
  dicts), ``quote`` text (CHECK ≤ ``MAX_QUOTE_CHARS``), ``note_md`` text nullable (CHECK ≤
  ``MAX_NOTE_CHARS``), ``color`` ``annotation_color`` default ``yellow``, ``created_at`` /
  ``updated_at``. ``tsv`` is a **generated** column
  (``to_tsvector('english', coalesce(quote,'') || ' ' || coalesce(note_md,''))``, STORED) with a
  GIN index. Indexes ``(paper_id, page)`` and ``artifact_id``. Deleting the paper, the artifact or
  the user deletes its annotations (CASCADE).
- ``papers.search_tsv`` tsvector (nullable) + GIN index, kept current by **database triggers** so
  no code path can forget it (design §7; sprint-4 decision "Paper text index"):
  - Weights: title **A**; author names and the current summary's ``tldr`` **B**; abstract and the
    current summary's ``content->'contributions'`` (a list of strings; other shapes tolerated)
    **C**. Config ``english``. The current summary is the highest ``version`` row of ``summaries``
    for the paper.
  - One SQL function ``paper_search_document(paper_id, title, abstract)`` computes the document
    (title/abstract are parameters because in a BEFORE trigger the new row is not in the table
    yet); a BEFORE INSERT OR UPDATE OF title, abstract row trigger on ``papers`` sets
    ``NEW.search_tsv``; statement-level AFTER triggers with transition tables
    (``REFERENCING NEW TABLE / OLD TABLE``) on ``paper_authors`` (insert/update/delete) refresh
    each affected paper once per statement — exploration inserts hundreds of ``paper_authors``
    rows per paper; a row-level ``AFTER UPDATE OF name`` trigger on ``authors`` refreshes the
    papers listing a renamed author (PostgreSQL forbids transition tables on triggers with a
    column list). The ``summaries`` refresh is a **deferred constraint trigger** (row-level,
    fires at COMMIT): the analyze step inserts the ``summaries`` row mid-transaction and must not
    take a write lock on the ``papers`` row while its later sub-steps make their LLM calls
    (the review_T21 step-lock invariant; transition tables cannot be deferred, hence row-level).
    Every refresh UPDATE sets only ``search_tsv``, so it does not fire the
    ``UPDATE OF title, abstract`` trigger and never recurses.
  - The migration backfills every existing row (the live DB has ~8.1k papers).
  - The existing library search (ILIKE + pg_trgm on the title) is untouched.

Downgrade drops the triggers, the functions, the index, the column, the annotations table and the
enum type.

Notes:
- Tables are declared as ``sqlalchemy.Table`` objects on a metadata carrying the shared
  ``NAMING_CONVENTION``, so constraint names match the models (and any future autogenerate).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.annotations import MAX_NOTE_CHARS, MAX_QUOTE_CHARS
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub definitions of the pre-existing tables this migration references, so the foreign keys
# resolve when the new table is created. They are never created from this metadata (only the
# tables in ``TABLES`` below are), they just provide the referent column for the DDL.
for _existing_table in ("papers", "artifacts", "users"):
    sa.Table(_existing_table, _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: The sprint-4 enum type (0002 creates it on fresh databases; here for pre-T40 databases).
NEW_ENUM_TYPES = ("annotation_color",)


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


annotations = sa.Table(
    "annotations",
    _metadata,
    _id(),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column(
        "artifact_id", sa.Uuid(), sa.ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    ),
    # Every annotation has an author; deleting the user deletes their annotations.
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("page", sa.Integer(), nullable=False),
    sa.Column("rects", postgresql.JSONB(), nullable=False),
    sa.Column("quote", sa.Text(), nullable=False),
    sa.Column("note_md", sa.Text(), nullable=True),
    sa.Column(
        "color",
        _enum("annotation_color"),
        nullable=False,
        server_default=_enum_default("annotation_color", "yellow"),
    ),
    # Generated column: full-text vector of quote + note (design §7/§9.3).
    sa.Column(
        "tsv",
        postgresql.TSVECTOR(),
        sa.Computed(
            "to_tsvector('english'::regconfig, coalesce(quote, '') || ' ' || "
            "coalesce(note_md, ''))",
            persisted=True,
        ),
        nullable=True,
    ),
    *_timestamps(),
    sa.CheckConstraint("page >= 1", name="page_positive"),
    sa.CheckConstraint(
        "jsonb_typeof(rects) = 'array' AND jsonb_array_length(rects) > 0",
        name="rects_non_empty_array",
    ),
    sa.CheckConstraint(f"char_length(quote) <= {MAX_QUOTE_CHARS}", name="quote_length"),
    sa.CheckConstraint(
        f"note_md IS NULL OR char_length(note_md) <= {MAX_NOTE_CHARS}", name="note_length"
    ),
    sa.Index("ix_annotations_paper_page", "paper_id", "page"),
    sa.Index("ix_annotations_artifact_id", "artifact_id"),
    sa.Index("ix_annotations_tsv", "tsv", postgresql_using="gin"),
)

#: Creation order; downgrade drops in reverse.
TABLES: list[sa.Table] = [annotations]


# --- the trigger-maintained papers.search_tsv -------------------------------------

#: The document function: title A; authors + current summary tldr B; abstract + current summary
#: contributions C. ``contributions`` is normally a list of strings; other JSON shapes are
#: tolerated (they contribute nothing). Title and abstract are **parameters**, not read from
#: ``papers``: in the BEFORE INSERT/UPDATE row trigger the new row is not in the table yet (and on
#: UPDATE the table still holds the old one), so reading by id would compute the wrong document.
DOCUMENT_FUNCTION = """
CREATE OR REPLACE FUNCTION paper_search_document(p_paper_id uuid, p_title text, p_abstract text)
RETURNS tsvector
LANGUAGE sql STABLE AS $$
  WITH cur AS (
    SELECT s.tldr, s.content -> 'contributions' AS contributions
    FROM summaries s
    WHERE s.paper_id = p_paper_id
    ORDER BY s.version DESC
    LIMIT 1
  )
  SELECT setweight(to_tsvector('english', coalesce(p_title, '')), 'A')
      || setweight(to_tsvector('english', coalesce((
            SELECT string_agg(a.name, ' ' ORDER BY pa.position)
            FROM paper_authors pa JOIN authors a ON a.id = pa.author_id
            WHERE pa.paper_id = p_paper_id
          ), '')), 'B')
      || setweight(to_tsvector('english', coalesce((SELECT tldr FROM cur), '')), 'B')
      || setweight(to_tsvector('english', coalesce(p_abstract, '')), 'C')
      || setweight(to_tsvector('english', coalesce((
            SELECT CASE WHEN jsonb_typeof(c.contributions) = 'array'
                        THEN (SELECT string_agg(e #>> '{}', ' ')
                              FROM jsonb_array_elements(c.contributions) AS e)
                        ELSE '' END
            FROM cur c
          ), '')), 'C');
$$;
"""

#: Row trigger on papers: BEFORE INSERT OR UPDATE OF title, abstract sets NEW.search_tsv. Column
#: defaults (the id) are already applied when a BEFORE INSERT trigger runs, so NEW.id is set.
PAPERS_ROW_TRIGGER_FUNCTION = """
CREATE OR REPLACE FUNCTION papers_set_search_tsv() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.search_tsv := paper_search_document(NEW.id, NEW.title, NEW.abstract);
  RETURN NEW;
END $$;
"""

#: Statement trigger function for tables whose transition rows carry ``paper_id`` (paper_authors,
#: summaries): refresh each affected paper once per statement.
REFRESH_BY_PAPER_FUNCTION = """
CREATE OR REPLACE FUNCTION refresh_papers_search_tsv() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
    WHERE p.id IN (SELECT paper_id FROM old_rows);
  ELSIF TG_OP = 'INSERT' THEN
    UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
    WHERE p.id IN (SELECT paper_id FROM new_rows);
  ELSE
    UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
    WHERE p.id IN (SELECT paper_id FROM new_rows UNION SELECT paper_id FROM old_rows);
  END IF;
  RETURN NULL;
END $$;
"""

#: Row trigger function for authors: a name change refreshes the papers that list the author
#: (via paper_authors). Row-level because PostgreSQL forbids transition tables on triggers with
#: a column list (``UPDATE OF name``); author renames are rare, so per-row is fine. Deleting an
#: author cascades to paper_authors, whose DELETE trigger covers it.
REFRESH_BY_AUTHOR_FUNCTION = """
CREATE OR REPLACE FUNCTION authors_search_tsv_row_refresh() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
  WHERE p.id IN (SELECT pa.paper_id FROM paper_authors pa WHERE pa.author_id = NEW.id);
  RETURN NULL;
END $$;
"""

#: Row trigger function for summaries (INSERT/UPDATE/DELETE). The trigger using it is a
#: **deferred constraint trigger** (see ``SUMMARIES_CONSTRAINT_TRIGGER``): the analyze step's
#: summarize sub-step inserts the ``summaries`` row mid-transaction and must not take a write
#: lock on the ``papers`` row while its later sub-steps make their LLM calls (the review_T21
#: step-lock invariant), so the refresh runs at COMMIT, not at statement end. Deferred
#: constraint triggers cannot carry transition tables, hence row-level (summaries are one row
#: per paper, so per-row is cheap).
REFRESH_BY_SUMMARY_FUNCTION = """
CREATE OR REPLACE FUNCTION summaries_search_tsv_row_refresh() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
    WHERE p.id = OLD.paper_id;
  ELSE
    UPDATE papers p SET search_tsv = paper_search_document(p.id, p.title, p.abstract)
    WHERE p.id = NEW.paper_id;
  END IF;
  RETURN NULL;
END $$;
"""

#: (trigger name, table, event, referencing, level, function). The refresh UPDATE sets only
#: search_tsv, which is not in the papers trigger's UPDATE OF title, abstract list, so it never
#: re-fires and never recurses.
TRIGGERS: list[tuple[str, str, str, str, str, str]] = [
    (
        "trg_papers_search_tsv",
        "papers",
        "BEFORE INSERT OR UPDATE OF title, abstract",
        "",
        "ROW",
        "papers_set_search_tsv",
    ),
    (
        "trg_paper_authors_search_tsv_ins",
        "paper_authors",
        "AFTER INSERT",
        "REFERENCING NEW TABLE AS new_rows",
        "STATEMENT",
        "refresh_papers_search_tsv",
    ),
    (
        "trg_paper_authors_search_tsv_upd",
        "paper_authors",
        "AFTER UPDATE",
        "REFERENCING NEW TABLE AS new_rows OLD TABLE AS old_rows",
        "STATEMENT",
        "refresh_papers_search_tsv",
    ),
    (
        "trg_paper_authors_search_tsv_del",
        "paper_authors",
        "AFTER DELETE",
        "REFERENCING OLD TABLE AS old_rows",
        "STATEMENT",
        "refresh_papers_search_tsv",
    ),
    (
        "trg_authors_search_tsv",
        "authors",
        "AFTER UPDATE OF name",
        "",
        "ROW",
        "authors_search_tsv_row_refresh",
    ),
]

#: The summaries refresh is a deferred constraint trigger (row-level, fires at COMMIT) so the
#: analyze step's summary INSERT does not write-lock the papers row mid-transaction.
SUMMARIES_CONSTRAINT_TRIGGER = (
    "CREATE CONSTRAINT TRIGGER trg_summaries_search_tsv "
    "AFTER INSERT OR UPDATE OR DELETE ON summaries "
    "DEFERRABLE INITIALLY DEFERRED "
    "FOR EACH ROW EXECUTE FUNCTION summaries_search_tsv_row_refresh()"
)

FUNCTIONS = (
    "paper_search_document(uuid, text, text)",
    "papers_set_search_tsv()",
    "refresh_papers_search_tsv()",
    "authors_search_tsv_row_refresh()",
    "summaries_search_tsv_row_refresh()",
)


def _create_enum_type(type_name: str) -> None:
    """Create a PG enum type only when missing (PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``).

    A guarded ``DO`` block works both online and offline and inside a transaction, so the
    upgrade is safe on fresh databases (where 0002 already created the type from the live
    ``PG_ENUMS``) and on databases migrated before T40.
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
    # The sprint-4 enum type. On fresh databases 0002 already created it from the live PG_ENUMS;
    # the guard makes this a no-op there and creates it on databases migrated before T40.
    for type_name in NEW_ENUM_TYPES:
        _create_enum_type(type_name)

    for table in TABLES:
        table.create(bind, checkfirst=True)

    # Additive: papers.search_tsv + GIN index.
    op.add_column("papers", sa.Column("search_tsv", postgresql.TSVECTOR(), nullable=True))
    op.create_index("ix_papers_search_tsv", "papers", ["search_tsv"], postgresql_using="gin")

    # The trigger-maintained index: functions, then triggers, then the backfill of every
    # existing row (the live DB has ~8.1k papers).
    op.execute(DOCUMENT_FUNCTION)
    op.execute(PAPERS_ROW_TRIGGER_FUNCTION)
    op.execute(REFRESH_BY_PAPER_FUNCTION)
    op.execute(REFRESH_BY_AUTHOR_FUNCTION)
    op.execute(REFRESH_BY_SUMMARY_FUNCTION)
    for name, table, event, referencing, level, function in TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {name} {event} ON {table} "
            f"{referencing + ' ' if referencing else ''}"
            f"FOR EACH {level} "
            f"EXECUTE FUNCTION {function}()"
        )
    op.execute(SUMMARIES_CONSTRAINT_TRIGGER)
    bind.execute(
        sa.text("UPDATE papers SET search_tsv = paper_search_document(id, title, abstract)")
    )


def downgrade() -> None:
    bind = op.get_bind()
    for name, table, _event, _referencing, _level, _function in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name} ON {table}")
    op.execute("DROP TRIGGER IF EXISTS trg_summaries_search_tsv ON summaries")
    for function in FUNCTIONS:
        op.execute(f"DROP FUNCTION IF EXISTS {function}")
    op.drop_index("ix_papers_search_tsv", table_name="papers")
    op.drop_column("papers", "search_tsv")
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
    for type_name in NEW_ENUM_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {type_name}")
