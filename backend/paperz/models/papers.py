"""Papers, identity, authors, artifacts and citations (design §4.1, §4.3).

Dedup/upsert/merge logic lives in :mod:`paperz.pipeline` (``dedup``, ``upsert``); this module only
defines the tables. ``papers.embedding`` / ``papers.embedding_model`` (design §4.1, migration
0007) are the paper-level pgvector embedding of title + abstract + tldr, with an HNSW index using
``vector_cosine_ops``. ``papers.search_tsv`` (migration 0016) is the paper-level full-text index
of design §7, maintained by database triggers (the ILIKE + pg_trgm title search stays for the
library list).
"""

import uuid
from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, SourceName
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import FieldSources, IdKind
from paperz.models import Base
from paperz.models.enums import (
    ReferenceSearchStatus,
    artifact_kind,
    id_kind,
    paper_status,
    pdf_status,
    reference_search_status,
    source_name,
    step_name,
)


class Paper(Base):
    """design §4.1 ``papers`` plus the column ``last_completed_step`` (crash recovery:
    the pipeline resumes from the paper's last completed step, design §6.7).

    ``field_sources`` records the provenance of each filled field (design §13.1), e.g.
    ``{"abstract": "s2", "venue": "crossref"}``.

    Sprint 6 (library model): ``in_library`` marks the papers the user added (was ``is_seed``);
    every other paper is a reference, created ``unprocessed`` from a reference list, and
    ``metadata_fetched_at`` records when the ``references`` step fetched its metadata.
    """

    __tablename__ = "papers"
    __table_args__ = (
        # One paper per external ID; NULLs are allowed and not indexed (partial unique indexes).
        Index("uq_papers_doi", "doi", unique=True, postgresql_where=text("doi IS NOT NULL")),
        Index(
            "uq_papers_arxiv_id",
            "arxiv_id",
            unique=True,
            postgresql_where=text("arxiv_id IS NOT NULL"),
        ),
        Index("uq_papers_s2_id", "s2_id", unique=True, postgresql_where=text("s2_id IS NOT NULL")),
        Index("uq_papers_pmid", "pmid", unique=True, postgresql_where=text("pmid IS NOT NULL")),
        Index("uq_papers_pmcid", "pmcid", unique=True, postgresql_where=text("pmcid IS NOT NULL")),
        Index(
            "uq_papers_citation_key",
            "citation_key",
            unique=True,
            postgresql_where=text("citation_key IS NOT NULL"),
        ),
        # Fuzzy title search (design §7): ILIKE + pg_trgm similarity.
        Index(
            "ix_papers_title_trgm",
            func.lower(text("title")).label("title_lower"),
            postgresql_using="gin",
            postgresql_ops={"title_lower": "gin_trgm_ops"},
        ),
        # Paper embedding (title + abstract + tldr, design §4.1/§6.5e), HNSW with cosine ops.
        # ``embedding_model`` records the producing model; changing it to another dimension needs
        # a migration and a re-embed.
        Index(
            "ix_papers_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        # Paper-level full-text index (design §7) over title (A), authors and the current
        # summary's tldr (B), abstract and the current summary's contributions (C), maintained by
        # database triggers (migration 0016), never by application code.
        Index("ix_papers_search_tsv", "search_tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    title: Mapped[str | None] = mapped_column(Text)
    abstract: Mapped[str | None] = mapped_column(Text)
    year: Mapped[int | None] = mapped_column(Integer)
    venue: Mapped[str | None] = mapped_column(Text)
    publication_date: Mapped[date | None] = mapped_column(Date)
    # External IDs, normalized as in contracts.sources.Identifier. bioRxiv/medRxiv papers are
    # DOIs (10.1101/...), so they live in ``doi``; there is no separate biorxiv_doi column.
    doi: Mapped[str | None] = mapped_column(String(255))
    arxiv_id: Mapped[str | None] = mapped_column(String(64))
    s2_id: Mapped[str | None] = mapped_column(String(40))
    pmid: Mapped[str | None] = mapped_column(String(16))
    pmcid: Mapped[str | None] = mapped_column(String(16))
    citation_key: Mapped[str | None] = mapped_column(String(255))
    # Sprint 6 (library model, migration 0020): was ``is_seed``. True only for papers a user
    # added to the library; every other paper is a reference (created from a reference list).
    in_library: Mapped[bool] = mapped_column(Boolean, server_default="false")
    # Sprint 6 (migration 0020): when the ``references`` step last fetched this paper's metadata
    # (NULL = never attempted). Set on every paper the step attempted, found or not.
    metadata_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    discovered_from: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("papers.id", ondelete="SET NULL")
    )
    # A paper created from a reference list starts ``unprocessed``; only adding it to the
    # library (a queue item) moves it to ``queued``.
    status: Mapped[PaperStatus] = mapped_column(
        paper_status, server_default=PaperStatus.UNPROCESSED.value
    )
    pdf_status: Mapped[PdfStatus] = mapped_column(
        pdf_status, server_default=PdfStatus.UNKNOWN.value
    )
    # Migration 0017: when the ``pdf_search`` step last ran a search for this
    # paper (set on every search, found or not; ``NULL`` = searched before the column existed).
    pdf_searched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    field_sources: Mapped[FieldSources | None] = mapped_column(JSONB)
    last_completed_step: Mapped[StepName | None] = mapped_column(step_name)
    # Paper embedding of title + abstract + tldr (design §6.5e), NULL until the analyze step
    # embeds the paper. Dimension is EMBEDDING_DIM (mistral-embed, 1024).
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(Text)
    # Migration 0010: which ``summaries`` version the paper embedding was computed from, so
    # the embed sub-step can tell an outdated embedding (new tldr after a re-summarize) from a
    # current one without anyone writing ``papers`` before the last LLM call of the step.
    embedding_summary_version: Mapped[int | None] = mapped_column(Integer)
    # The paper's full-text search vector (migration 0016, design §7: title A; authors + current
    # summary tldr B; abstract + current summary contributions C). NULL until the 0016
    # backfill/trigger runs; kept current by triggers on papers, paper_authors, authors and
    # summaries, so no code path can forget it. TSVECTOR has no Python type, hence Mapped[Any]
    # like Chunk.tsv. The ILIKE + pg_trgm title search stays as it is.
    search_tsv: Mapped[Any] = mapped_column(TSVECTOR, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperAlias(Base):
    """Merge bookkeeping (design §4.1): when two paper rows are merged, the dropped row's
    external IDs are kept here so lookups still resolve to the kept ``paper_id``."""

    __tablename__ = "paper_aliases"
    __table_args__ = (
        Index("uq_paper_aliases_kind_value", "kind", "value", unique=True),
        Index("ix_paper_aliases_paper_id", "paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    kind: Mapped[IdKind] = mapped_column(id_kind)
    value: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Author(Base):
    """design §4.1 ``authors``. ``s2_author_id``/``orcid`` are unique when present, so dedup can
    merge author rows instead of duplicating them."""

    __tablename__ = "authors"
    __table_args__ = (
        Index(
            "uq_authors_s2_author_id",
            "s2_author_id",
            unique=True,
            postgresql_where=text("s2_author_id IS NOT NULL"),
        ),
        Index("uq_authors_orcid", "orcid", unique=True, postgresql_where=text("orcid IS NOT NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    name: Mapped[str] = mapped_column(Text)
    s2_author_id: Mapped[str | None] = mapped_column(String(64))
    orcid: Mapped[str | None] = mapped_column(String(19))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperAuthor(Base):
    """design §4.1 ``paper_authors``: ordered many-to-many between papers and authors."""

    __tablename__ = "paper_authors"

    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("authors.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Artifact(Base):
    """design §4.1 ``artifacts``: landing URLs, PDFs (``storage_key`` into the blob store,
    deduplicated by ``sha256``), datasets, code, ...

    Artifact extraction (design §6.4): there is **no separate candidates table** — the parse
    step's regex pass stores its hits directly as rows with ``source = regex_extracted``
    (``SourceName.REGEX_EXTRACTED``) and the matched string as ``label``, and the
    ``extract_artifacts`` analysis sub-step writes its verdicts as rows with
    ``source = llm_extracted``, deduplicated by ``(paper_id, url)``; a hit the LLM classifies
    irrelevant is deleted again (a re-parse re-runs the regex pass). The two passes stay
    distinguishable by ``source``, so no extra ``confidence``/``status`` columns are needed on
    this table.
    """

    __tablename__ = "artifacts"
    __table_args__ = (Index("ix_artifacts_paper_id", "paper_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    kind: Mapped[ArtifactKind] = mapped_column(artifact_kind)
    url: Mapped[str | None] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(String(255))
    sha256: Mapped[str | None] = mapped_column(String(64))
    mime: Mapped[str | None] = mapped_column(String(127))
    source: Mapped[SourceName | None] = mapped_column(source_name)
    label: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Citation(Base):
    """design §4.3 ``citations``: one row per (citing paper, cited paper) edge.

    ``cited_id`` is NULL while the reference is unresolved (``raw_reference`` then holds the raw
    string). ``contexts`` is JSONB holding the in-text citation contexts as a **list** of elements
    ``{"sentence": str, "section_kind": SectionKind value, "page": int | null, "source": str}``
    (one per mention; GROBID mentions from the parse step, S2 contexts — ``source`` says
    which, and duplicates are merged on ``sentence``). The column default is the empty object
    ``{}``; once contexts are written the value is a list. ``sources`` is a text[] of
    ``SourceName`` values, per design §4.3.

    The ``raw_*`` columns (migration 0014) are the structured fields of a **raw** (unresolved)
    reference: ``raw_title`` / ``raw_year`` / ``raw_authors`` (a short display form such as
    ``"A. Radford, J. W. Kim et al."``) / ``raw_venue`` / ``raw_url`` (the reference's http(s)
    URL). They are filled when a raw citation is created or updated (GROBID parse, id-less S2
    reference) and backfilled from ``raw_reference`` by 0014; for resolved rows
    (``cited_id`` set) they may stay NULL — the API falls back to the cited paper's metadata.

    Migration 0024 (R3, citation details): ``raw_volume`` / ``raw_first_page`` /
    ``raw_last_page`` — the volume and page range GROBID wrote in the reference's
    ``biblScope`` (kept as text), filled where NULL by
    :func:`paperz.pipeline.references.fill_raw_reference_fields` and wherever raw edges are
    created; the backfill devtool ``paperz.devtools.backfill_reference_details`` fills them
    from the stored TEI. They feed the citation key the ``reference-search`` job matches with.

    Migration 0023 (follow-up round 2026-12-14, reference resolution): ``search_status`` /
    ``search_attempts`` / ``searched_at`` track the background ``reference-search`` job's work on
    a raw edge. ``search_status`` is NULL for linked edges and for raw edges of non-library
    papers stored before 0023; otherwise ``pending`` (waiting for the job), ``no_match``,
    ``web`` (a non-scholarly link, never searched) or ``not_searchable`` (no plausible title).
    """

    __tablename__ = "citations"
    __table_args__ = (
        # At most one edge between two papers. Rows with cited_id NULL (unresolved) are not
        # covered, so several raw references of one citing paper are allowed.
        Index(
            "uq_citations_citing_cited",
            "citing_id",
            "cited_id",
            unique=True,
            postgresql_where=text("cited_id IS NOT NULL"),
        ),
        Index("ix_citations_citing_id", "citing_id"),
        Index("ix_citations_cited_id", "cited_id"),
        # Migration 0023: the pending raw edges the reference-search job picks up.
        Index(
            "ix_citations_search_pending",
            "citing_id",
            postgresql_where=text("search_status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    citing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    cited_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    raw_reference: Mapped[str | None] = mapped_column(Text)
    # Migration 0014: structured fields of the raw reference, see the class docstring.
    raw_title: Mapped[str | None] = mapped_column(Text)
    raw_year: Mapped[int | None] = mapped_column(Integer)
    raw_authors: Mapped[str | None] = mapped_column(Text)
    raw_venue: Mapped[str | None] = mapped_column(Text)
    raw_url: Mapped[str | None] = mapped_column(Text)
    # Migration 0024 (R3, citation details): volume / page range as written in the reference.
    raw_volume: Mapped[str | None] = mapped_column(Text)
    raw_first_page: Mapped[str | None] = mapped_column(Text)
    raw_last_page: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    # jsonb: the default is the empty object ``{}``; once contexts are written (parse step, S2)
    # the value is a list of elements, see the class docstring. Typed ``Any`` because
    # both shapes occur.
    contexts: Mapped[Any] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # Migration 0023: the background reference-search job's status of this raw edge (NULL when
    # the edge is linked or predates 0023 and belongs to a non-library paper).
    search_status: Mapped[ReferenceSearchStatus | None] = mapped_column(reference_search_status)
    search_attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    searched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
