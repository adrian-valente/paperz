"""Parsing and analysis tables (design §4.2 full text, §4.3 citations, §4.4 types and summaries).

Created by T14 (migration 0007). Producers: T20 (parse step) writes ``paper_texts``,
``paper_sections``, ``chunks`` and merges citation contexts; T21a/T21b (analyze step) write
``paper_classifications``, ``citation_classifications`` and ``summaries``; T17 seeds
``paper_types`` / ``citation_types`` (migration 0008). Consumers: T22 (API), T23-T25 (frontend).

Representation choices (binding for T21a/T21b/T22, design §3 "human overrides"):

- **Human and LLM rows coexist** because ``source`` (``classification_source``: ``llm`` |
  ``human``) is part of every uniqueness key: ``paper_classifications`` is unique per
  ``(paper_id, source)`` and ``citation_classifications`` per ``(citation_id, citation_type_id,
  source)``. Reprocessing upserts the ``llm`` row in place and never touches the ``human`` row;
  the effective value is the human row when present, else the LLM row. The LLM suggestion stays
  visible next to the human value in the UI (design §17 Q3).
- Every LLM output row stores ``model``, ``prompt_version`` (the composite version string the
  ``LlmClient`` contract passes around: template version + taxonomy versions) and the taxonomy
  row version it was produced against (``paper_type_version`` / ``citation_type_version``), plus
  ``stale`` — set by T22 when a taxonomy or prompt version changes — and ``created_at``.
- **Artifacts** (``papers.Artifact``): T20's regex pass stores its hits directly as ``artifacts``
  rows with ``source = regex_extracted`` (``SourceName.REGEX_EXTRACTED`` already exists) and the
  matched string as ``label``; T21b's LLM pass writes its verdicts as ``artifacts`` with
  ``source = llm_extracted``, deduplicated by ``(paper_id, url)``. A hit the LLM calls irrelevant
  is removed again by T21b (the regex pass re-creates it on re-parse), so no separate candidates
  table and no extra columns on ``artifacts`` are needed — the smallest change that keeps the
  two passes distinguishable. See the ``Artifact`` docstring in ``paperz.models.papers``.
"""

import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    ARRAY,
    Boolean,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.domain import ClassificationSource, SectionKind
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.models import Base
from paperz.models.enums import classification_source, section_kind


class PaperText(Base):
    """design §4.2 ``paper_texts``: one row per parsed paper (``paper_id`` is the PK).

    The raw GROBID TEI lives in the blob store under ``tei_storage_key``; the parsed document is
    normalized into ``paper_sections`` / ``chunks``, so this row only records *that* the paper
    was parsed, when, and with which GROBID version.
    """

    __tablename__ = "paper_texts"

    paper_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), primary_key=True
    )
    tei_storage_key: Mapped[str | None] = mapped_column(Text)
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    grobid_version: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperSection(Base):
    """design §4.2 ``paper_sections``: one row per body section, in document order.

    ``kind`` is the heuristic section kind (T15 assigns it from the heading); ``number`` keeps
    the GROBID numbering (``"3.1"``) when present. ``page_from``/``page_to`` come from GROBID's
    teiCoordinates. Unique per ``(paper_id, ordinal)`` so a re-parse can replace the set
    idempotently.
    """

    __tablename__ = "paper_sections"
    __table_args__ = (
        Index("uq_paper_sections_paper_ordinal", "paper_id", "ordinal", unique=True),
        Index("ix_paper_sections_paper_kind", "paper_id", "kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[SectionKind] = mapped_column(section_kind)
    heading: Mapped[str | None] = mapped_column(Text)
    number: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    page_from: Mapped[int | None] = mapped_column(Integer)
    page_to: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Chunk(Base):
    """design §4.2 ``chunks``: ~500-token passages of a parsed paper, respecting section
    boundaries (T20's chunker), with page ranges for the reader.

    ``embedding`` is the pgvector column (``vector(EMBEDDING_DIM)``, ``mistral-embed`` by
    default) with an HNSW index using ``vector_cosine_ops``; ``embedding_model`` records which
    model produced the vector (a model change requires a re-embed). ``tsv`` is the full-text
    search vector, maintained by SQL (``to_tsvector``) with a GIN index; it is declared
    ``Mapped[Any]`` because SQLAlchemy's ``TSVECTOR`` type has no Python type.
    """

    __tablename__ = "chunks"
    __table_args__ = (
        Index("uq_chunks_paper_ordinal", "paper_id", "ordinal", unique=True),
        Index("ix_chunks_section_id", "section_id"),
        Index(
            "ix_chunks_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    section_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("paper_sections.id", ondelete="CASCADE")
    )
    ordinal: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    page_from: Mapped[int | None] = mapped_column(Integer)
    page_to: Mapped[int | None] = mapped_column(Integer)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(Text)
    tsv: Mapped[Any] = mapped_column(TSVECTOR, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperType(Base):
    """design §4.4 ``paper_types``: the versioned paper-type taxonomy (seeded by T17, migration
    0008; edited through the admin API by T22).

    Unique per ``(key, version)``; at most one **active** row per key (partial unique index) —
    editing a type inserts a new version and deactivates the old one, and T22 marks dependent
    outputs (``paper_classifications``, ``summaries``) stale. ``summary_schema`` is the JSON
    schema the type-directed summary must follow, ``summary_instructions`` the prompt section,
    and ``secondary_fields`` the extra fields included when this type is a secondary type.
    """

    __tablename__ = "paper_types"
    __table_args__ = (
        Index("uq_paper_types_key_version", "key", "version", unique=True),
        Index("uq_paper_types_active_key", "key", unique=True, postgresql_where=text("active")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    summary_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    summary_instructions: Mapped[str | None] = mapped_column(Text)
    secondary_fields: Mapped[list[str]] = mapped_column(
        ARRAY(Text), server_default=text("'{}'::text[]")
    )
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CitationType(Base):
    """design §4.3 ``citation_types``: the versioned citation-type taxonomy ("why B cites A"),
    seeded by T17 (migration 0008). Same versioning rules as ``paper_types``; ``prompt_hint``
    is rendered into the ``classify_citations`` prompt.
    """

    __tablename__ = "citation_types"
    __table_args__ = (
        Index("uq_citation_types_key_version", "key", "version", unique=True),
        Index("uq_citation_types_active_key", "key", unique=True, postgresql_where=text("active")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    key: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    prompt_hint: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperClassification(Base):
    """design §4.4 ``paper_classifications``: the paper's type, from the LLM (T21a) or a human
    override (T22's ``PATCH /papers/{id}``).

    **Human overrides:** ``source`` is part of the uniqueness key ``(paper_id, source)``, so one
    ``llm`` row and one ``human`` row coexist per paper (design §3: a human value is never
    overwritten by reprocessing; the LLM suggestion is still stored and shown). Re-classification
    upserts the ``llm`` row in place (classifications are not versioned; ``summaries`` are).
    ``paper_type_version`` is the version of the ``paper_types`` row the prompt was built from;
    ``stale`` is set when that version is no longer the active one.
    """

    __tablename__ = "paper_classifications"
    __table_args__ = (
        Index("uq_paper_classifications_paper_source", "paper_id", "source", unique=True),
        Index("ix_paper_classifications_primary_type_id", "primary_type_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    primary_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_types.id", ondelete="RESTRICT")
    )
    secondary_type_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(PG_UUID(as_uuid=True)), server_default=text("'{}'::uuid[]")
    )
    confidence: Mapped[float | None] = mapped_column(Double)
    rationale: Mapped[str | None] = mapped_column(Text)
    source: Mapped[ClassificationSource] = mapped_column(
        classification_source, server_default=ClassificationSource.LLM.value
    )
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    paper_type_version: Mapped[int | None] = mapped_column(Integer)
    stale: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CitationClassification(Base):
    """design §4.3 ``citation_classifications``: why one citation edge cites (multi-label: one
    row per (citation, type)). Same human-override representation as ``paper_classifications``:
    unique per ``(citation_id, citation_type_id, source)``, so an ``llm`` and a ``human`` row
    coexist per edge and type. ``citation_type_version`` records the ``citation_types`` version
    used; ``stale`` marks rows whose taxonomy version is no longer active.
    """

    __tablename__ = "citation_classifications"
    __table_args__ = (
        Index(
            "uq_citation_classifications_citation_type_source",
            "citation_id",
            "citation_type_id",
            "source",
            unique=True,
        ),
        Index("ix_citation_classifications_citation_type_id", "citation_type_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    citation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("citations.id", ondelete="CASCADE"))
    citation_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("citation_types.id", ondelete="RESTRICT")
    )
    confidence: Mapped[float | None] = mapped_column(Double)
    rationale: Mapped[str | None] = mapped_column(Text)
    source: Mapped[ClassificationSource] = mapped_column(
        classification_source, server_default=ClassificationSource.LLM.value
    )
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    citation_type_version: Mapped[int | None] = mapped_column(Integer)
    stale: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Summary(Base):
    """design §4.4 ``summaries``: the type-directed structured summary of a paper, written by
    T21a's summarize sub-step following the primary type's ``summary_schema`` plus the secondary
    types' ``secondary_fields``.

    Summaries are **versioned per paper**: re-summarizing inserts a new ``(paper_id, version)``
    row (the UI reads the highest version); ``version`` is the summary's own version, distinct
    from ``paper_type_version`` (the taxonomy version the schema came from) and
    ``prompt_version``. ``content`` holds the schema-shaped fields plus ``contributions``;
    ``tldr`` is the ≤2-sentence summary also used for the paper embedding. ``stale`` is set when
    the type's schema or the prompt changed after this row was written.
    """

    __tablename__ = "summaries"
    __table_args__ = (Index("uq_summaries_paper_version", "paper_id", "version", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    primary_type_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paper_types.id", ondelete="RESTRICT")
    )
    content: Mapped[dict[str, Any]] = mapped_column(JSONB)
    tldr: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    paper_type_version: Mapped[int | None] = mapped_column(Integer)
    stale: Mapped[bool] = mapped_column(Boolean, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
