"""Label pools, labels, aliases and per-paper labellings (design §4.5, §6.5c, §9.5;
planning/2026-11-30-sprint-3.md T29; migration 0012).

Producers: T32 (the labelling sub-step) writes ``labels`` (proposed new labels, with embedding),
``paper_labels`` and ``paper_pool_labelings``; T33 (labels service/API) writes human rows, renames
(aliases) and merges. Consumers: T33 (labels API, library filters), T34 (review pages select labels
with new papers since ``review_pages.built_through``), T35/T36 (frontend).

Representation choices (binding for T32/T33, design §3 "human overrides win", §9.5):

- **Human and LLM rows coexist on ``paper_labels``** because ``source``
  (``paper_label_source``: ``llm`` | ``human``) is part of the uniqueness key
  ``(paper_id, label_id, source)``. (Re)labelling replaces the ``llm`` rows of a pool and never
  touches ``human`` rows; a human removal is a ``source = human, rejected = true`` row — the LLM
  row is kept next to it, so the UI can show "LLM suggested, you removed", and the LLM never
  re-adds the label.
- **``paper_pool_labelings``** is one row per ``(paper_id, pool_id)``: the record that makes a
  labelling "current" even when it produced no label. ``prompt_version`` carries the basis
  (``|basis=full_text`` / ``|basis=abstract``, like the abstract-based type classification), so a
  paper parked at ``needs_pdf`` is labelled from title + abstract and relabelled from the full
  text once parsed. ``pool_version`` + ``stale`` implement "editing a pool bumps its version and
  marks its labellings stale" (sprint-3 decision; relabel is a manual bulk action).
- **``labels``** are unique per ``(pool_id, lower(name))`` among non-merged labels (partial unique
  index): a merged label keeps its row (``merged_into`` points at the target) and its name becomes
  free again. ``label_aliases`` (from renames and merges) are unique per pool on ``lower(alias)``;
  ``pool_id`` is stored on the alias row so the index does not need a join. ``embedding`` is the
  label's pgvector embedding (name + description, ``mistral-embed``, ``EMBEDDING_DIM``) with an
  HNSW index using ``vector_cosine_ops`` — the dedup thresholds in
  ``settings['labels.dedup']`` act on cosine similarity over it (design §6.5c).
"""

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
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
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.labels import (
    DEFAULT_MAX_LABELS_PER_PAPER,
    LabelCreatedBy,
    PaperLabelSource,
)
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.models import Base
from paperz.models.enums import label_created_by, paper_label_source


class LabelPool(Base):
    """design §4.5 ``label_pools``: a user-defined label pool ("Topics", "Organisms / systems").

    paperz starts with no pools (sprint-3 decision); the user creates them in the UI. Editing
    ``description`` or ``guidance`` bumps ``version`` and marks that pool's
    ``paper_pool_labelings`` stale (T33). Archiving sets ``archived_at`` instead of deleting, and
    frees the name: the partial unique index on ``lower(name)`` covers only non-archived pools.

    ``auto_label = false`` is a **manual pool** (R3, e.g. the seeded "My labels"): the LLM never
    labels it — the ``label`` sub-step and the ``pdf_search`` abstract hook skip it, its labelling
    is always current (no ``paper_pool_labelings`` row is needed), and "Label existing papers"
    refuses it. Only humans put its labels on papers. Changing ``auto_label`` does not bump
    ``version``: switching a pool from auto to manual stops future labelling but keeps the
    existing rows.
    """

    __tablename__ = "label_pools"
    __table_args__ = (
        Index(
            "uq_label_pools_name",
            func.lower(text("name")).label("name_lower"),
            unique=True,
            postgresql_where=text("archived_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    # Free-form guidance rendered into the ``label_paper`` prompt (design §6.5c).
    guidance: Mapped[str | None] = mapped_column(Text)
    # R3: false = manual pool, never labelled by the LLM (migration 0015).
    auto_label: Mapped[bool] = mapped_column(Boolean, server_default="true")
    max_labels_per_paper: Mapped[int] = mapped_column(
        Integer, server_default=str(DEFAULT_MAX_LABELS_PER_PAPER)
    )
    # Bumped by T33 whenever description/guidance changes; stored on ``paper_pool_labelings``.
    version: Mapped[int] = mapped_column(Integer, server_default="1")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Label(Base):
    """design §4.5 ``labels``: one label of a pool (migration 0012 extends the design sketch with
    ``description``, ``embedding``/``embedding_model``, ``merged_into`` and
    ``created_from_paper_id``).

    Unique per ``(pool_id, lower(name))`` among **non-merged** labels (partial unique index), so
    merging X into Y frees X's name. ``embedding`` (name + description, HNSW + cosine ops) drives
    both the top-K candidate selection for large pools (``settings['labels.top_k']``) and the
    new-label dedup thresholds (design §6.5c).
    """

    __tablename__ = "labels"
    __table_args__ = (
        Index(
            "uq_labels_pool_name",
            "pool_id",
            func.lower(text("name")).label("name_lower"),
            unique=True,
            postgresql_where=text("merged_into IS NULL"),
        ),
        Index("ix_labels_pool_id", "pool_id"),
        Index("ix_labels_merged_into", "merged_into"),
        Index(
            "ix_labels_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("label_pools.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(Text)
    # Set by a merge (T33): this label was merged into the target; its name/aliases moved over and
    # its review page was appended to the target's revision history (design §9.5).
    merged_into: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("labels.id", ondelete="SET NULL")
    )
    created_by: Mapped[LabelCreatedBy] = mapped_column(label_created_by)
    # The paper whose labelling proposed this label (NULL for human-created labels).
    created_from_paper_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("papers.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LabelAlias(Base):
    """design §4.5 ``label_aliases``: old names kept after a rename or a merge, so the LLM (and
    search) still resolves them to the label.

    Unique per pool on ``lower(alias)`` — ``pool_id`` is stored on the alias row precisely so this
    index needs no join (a merge repoints the alias rows to the target label, keeping the pool).
    """

    __tablename__ = "label_aliases"
    __table_args__ = (
        Index(
            "uq_label_aliases_pool_alias",
            "pool_id",
            func.lower(text("alias")).label("alias_lower"),
            unique=True,
        ),
        Index("ix_label_aliases_label_id", "label_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    label_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"))
    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("label_pools.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperLabel(Base):
    """design §4.5 ``paper_labels``: one row per (paper, label, source) — migration 0012 adds
    ``rejected``, ``model`` and ``prompt_version`` to the design sketch.

    **Human overrides** (design §3): ``source`` is part of the uniqueness key, so one ``llm`` and
    one ``human`` row coexist per (paper, label). (Re)labelling (T32) replaces the ``llm`` rows of a
    pool and never touches ``human`` rows; a human removal writes
    ``source = human, rejected = true`` and the LLM never re-adds that label to the paper. The
    kept ``llm`` row lets the UI show "LLM suggested, you removed".
    """

    __tablename__ = "paper_labels"
    __table_args__ = (
        Index("uq_paper_labels_paper_label_source", "paper_id", "label_id", "source", unique=True),
        # Label pages list a label's papers; the paper page lists a paper's labels.
        Index("ix_paper_labels_label_id", "label_id"),
        Index("ix_paper_labels_paper_id", "paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    label_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"))
    source: Mapped[PaperLabelSource] = mapped_column(
        paper_label_source, server_default=PaperLabelSource.LLM.value
    )
    # Human removal marker: this row records that a user removed the label from the paper.
    rejected: Mapped[bool] = mapped_column(Boolean, server_default="false")
    confidence: Mapped[float | None] = mapped_column(Double)
    rationale: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    # Composite prompt version incl. the basis (``|basis=full_text`` / ``|basis=abstract``).
    prompt_version: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperPoolLabeling(Base):
    """Migration 0012 / sprint-3 decision: one row per ``(paper_id, pool_id)`` — the record that
    makes a labelling "current" even when it produced no label (the LLM may assign zero labels).

    ``pool_version`` is the ``label_pools.version`` the run saw and ``stale`` is set by T33 when
    the pool is edited (version bump); ``prompt_version`` carries the basis, so an abstract-basis
    labelling is redone from the full text once the paper is parsed (U2 predicate, like the
    abstract-based type classification). Currency (T32, ``analyze/currency.py``): model,
    prompt version, pool version and basis match and not stale.
    """

    __tablename__ = "paper_pool_labelings"
    __table_args__ = (
        Index("uq_paper_pool_labelings_paper_pool", "paper_id", "pool_id", unique=True),
        # T33 marks a whole pool's labellings stale on a version bump.
        Index("ix_paper_pool_labelings_pool_id", "pool_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    pool_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("label_pools.id", ondelete="CASCADE"))
    model: Mapped[str | None] = mapped_column(Text)
    # Composite prompt version incl. the basis (``|basis=...``).
    prompt_version: Mapped[str | None] = mapped_column(Text)
    pool_version: Mapped[int | None] = mapped_column(Integer)
    stale: Mapped[bool] = mapped_column(Boolean, server_default="false")
    labelled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
