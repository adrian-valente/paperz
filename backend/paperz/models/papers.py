"""Papers, identity, authors, artifacts and citations (design §4.1, §4.3).

Dedup/upsert/merge logic is T4b's job; this module only defines the tables. The sprint-1
subset of §4.1 deliberately omits ``embedding`` and ``search_tsv``: the embedding model (and
with it the vector dimension) is not chosen in sprint 1, and sprint-1 search is ILIKE +
pg_trgm only. A sprint-2 migration adds both columns.
"""

import uuid
from datetime import date, datetime
from typing import Any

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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, SourceName
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import FieldSources, IdKind
from paperz.models import Base
from paperz.models.enums import (
    artifact_kind,
    id_kind,
    paper_status,
    pdf_status,
    source_name,
    step_name,
)


class Paper(Base):
    """design §4.1 ``papers`` plus the T6 column ``last_completed_step`` (crash recovery:
    the pipeline resumes from the paper's last completed step, design §6.7).

    ``field_sources`` records the provenance of each filled field (design §13.1), e.g.
    ``{"abstract": "s2", "venue": "crossref"}``.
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
        # Fuzzy title search (design §7): sprint 1 uses ILIKE + pg_trgm similarity.
        Index(
            "ix_papers_title_trgm",
            func.lower(text("title")).label("title_lower"),
            postgresql_using="gin",
            postgresql_ops={"title_lower": "gin_trgm_ops"},
        ),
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
    is_seed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    min_depth: Mapped[int] = mapped_column(Integer, server_default="0")
    added_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    discovered_from: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("papers.id", ondelete="SET NULL")
    )
    status: Mapped[PaperStatus] = mapped_column(
        paper_status, server_default=PaperStatus.QUEUED.value
    )
    pdf_status: Mapped[PdfStatus] = mapped_column(
        pdf_status, server_default=PdfStatus.UNKNOWN.value
    )
    field_sources: Mapped[FieldSources | None] = mapped_column(JSONB)
    last_completed_step: Mapped[StepName | None] = mapped_column(step_name)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperAlias(Base):
    """T4b merge bookkeeping (design §4.1): when two paper rows are merged, the dropped row's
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
    """design §4.1 ``authors``. ``s2_author_id``/``orcid`` are unique when present, so T4b can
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
    deduplicated by ``sha256``), datasets, code, ..."""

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
    string). ``contexts`` stays empty in sprint 1 (no GROBID); S2 citation contexts land there in
    sprint 2. ``sources`` is a text[] of ``SourceName`` values, per design §4.3.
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
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    citing_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    cited_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    raw_reference: Mapped[str | None] = mapped_column(Text)
    sources: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'::text[]"))
    contexts: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
