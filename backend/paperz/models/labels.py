"""Labels, aliases and per-paper labellings (design §4.5, §6.5c, §9.5; migrations 0012 and 0022).

Labels form **one library-wide vocabulary** (follow-up round 2026-12-14, migration 0022): the
pools of migration 0012 are gone, and one ``label_paper`` call per paper labels it against the
whole vocabulary. Producers: the ``label`` analysis sub-step writes ``labels`` (proposed new
labels, with embedding), ``paper_labels`` and ``paper_labelings``; the labels service
(:mod:`paperz.labels`) writes human rows, renames (aliases) and merges. Consumers: the labels API
and library filters, the review engine (selects labels with new papers since
``review_pages.built_through``) and the frontend.

Representation choices (design §3 "human overrides win", §9.5):

- **Human and LLM rows coexist on ``paper_labels``** because ``source``
  (``paper_label_source``: ``llm`` | ``human``) is part of the uniqueness key
  ``(paper_id, label_id, source)``. (Re)labelling replaces the paper's ``llm`` rows and never
  touches ``human`` rows; a human removal is a ``source = human, rejected = true`` row — the LLM
  row is kept next to it, so the UI can show "LLM suggested, you removed", and the LLM never
  re-adds the label.
- **``paper_labelings``** is one row per paper: the record that makes a labelling "current" even
  when it produced no label. ``prompt_version`` carries the basis (``|basis=full_text`` /
  ``|basis=abstract``, like the abstract-based type classification), so a paper parked at
  ``needs_pdf`` is labelled from title + abstract and relabelled from the full text once parsed.
  ``labelling_version`` is the ``labels.labelling`` setting version the run saw; editing the
  guidance or the budget bumps it and marks the labellings stale (relabel is the manual bulk
  action, ``POST /labelling/label-papers``).
- **``labels``** are unique on ``lower(name)`` among non-merged labels (partial unique index): a
  merged label keeps its row (``merged_into`` points at the target) and its name becomes free
  again. ``label_aliases`` (from renames and merges) are unique on ``lower(alias)``.
  ``embedding`` is the label's pgvector embedding (name + description, ``mistral-embed``,
  ``EMBEDDING_DIM``) with an HNSW index using ``vector_cosine_ops`` — the dedup thresholds in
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

from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.models import Base
from paperz.models.enums import label_created_by, paper_label_source


class Label(Base):
    """design §4.5 ``labels``: one label of the library-wide vocabulary (migration 0012 created
    it pool-scoped; migration 0022 drops ``pool_id`` and makes the name unique on ``lower(name)``
    among **non-merged** labels — partial unique index — so merging X into Y frees X's name.
    ``embedding`` (name + description, HNSW + cosine ops) drives both the top-K candidate selection
    for large vocabularies (``settings['labels.top_k']``) and the new-label dedup thresholds
    (design §6.5c)."""

    __tablename__ = "labels"
    __table_args__ = (
        Index(
            "uq_labels_name",
            func.lower(text("name")).label("name_lower"),
            unique=True,
            postgresql_where=text("merged_into IS NULL"),
        ),
        Index("ix_labels_merged_into", "merged_into"),
        Index(
            "ix_labels_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBEDDING_DIM))
    embedding_model: Mapped[str | None] = mapped_column(Text)
    # Set by a merge: this label was merged into the target; its name/aliases moved over and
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

    Unique on ``lower(alias)`` across the whole vocabulary (migration 0022 dropped the per-pool
    ``pool_id`` column when the pools went away)."""

    __tablename__ = "label_aliases"
    __table_args__ = (
        Index(
            "uq_label_aliases_alias",
            func.lower(text("alias")).label("alias_lower"),
            unique=True,
        ),
        Index("ix_label_aliases_label_id", "label_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    label_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("labels.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class PaperLabel(Base):
    """design §4.5 ``paper_labels``: one row per (paper, label, source) — migration 0012 adds
    ``rejected``, ``model`` and ``prompt_version`` to the design sketch.

    **Human overrides** (design §3): ``source`` is part of the uniqueness key, so one ``llm`` and
    one ``human`` row coexist per (paper, label). (Re)labelling replaces the paper's ``llm`` rows
    and never touches ``human`` rows; a human removal writes ``source = human, rejected = true``
    and the LLM never re-adds that label to the paper. The kept ``llm`` row lets the UI show
    "LLM suggested, you removed".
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


class PaperLabeling(Base):
    """Migration 0022: one row per paper — the record that makes the paper's labelling
    "current" even when it produced no label (the LLM may assign zero labels).

    ``labelling_version`` is the ``labels.labelling`` setting version the run saw and ``stale`` is
    set when the setting is edited (version bump); ``prompt_version`` carries the basis, so an
    abstract-basis labelling is redone from the full text once the paper is parsed (like the
    abstract-based type classification). Currency (``pipeline/steps/analyze/currency.py``):
    model, prompt version, labelling version and basis match and not stale.
    """

    __tablename__ = "paper_labelings"
    __table_args__ = (Index("uq_paper_labelings_paper", "paper_id", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    model: Mapped[str | None] = mapped_column(Text)
    # Composite prompt version incl. the basis (``|basis=...``).
    prompt_version: Mapped[str | None] = mapped_column(Text)
    labelling_version: Mapped[int | None] = mapped_column(Integer)
    stale: Mapped[bool] = mapped_column(Boolean, server_default="false")
    labelled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
