"""The R6 reference-check table (design §6.4 step 3; planning/2026-12-04-sprint-4.md,
"Follow-up round R4-R7", row References).

``reference_checks`` records every **ambiguous** reference item of a citing paper: the
deterministic layer (``paperz.references``) decided the clear cases and left these as
pending. The ``check_references`` analysis sub-step sends one paper's pending items to the
LLM in a single batched call (task ``LlmTask.CHECK_REFERENCES``) and writes the verdict
back onto the row (``state = decided``, ``verdict`` / ``basis`` / ``work_kind`` /
``confidence`` / ``reason`` / ``model`` / ``prompt_version`` / ``decided_at``), then applies
it (``paperz.references.apply``).

- ``reference_json`` is the reference **as written** in the citing paper (title, authors,
  year, venue, URL, identifiers, raw string) - what the edge shows until decided.
- ``candidate_json`` is the candidate the check is about (the S2 link's target, or the
  title-search candidate), with its ``source``; ``NULL`` for a pure artifact check.
- ``item_key`` is the item's stable identity within the paper (``grobid:<xml:id>`` or
  ``s2:<id-or-title>``); the partial unique index keeps one pending row per item, and a
  re-parse deletes the paper's pending rows before recording the new ones (supersede).
- ``citation_id`` points at the edge the check is about when one exists (``SET NULL`` on
  edge deletion - e.g. a ``not_a_reference`` verdict deleting its own edge).

The ``kind`` / ``state`` / ``verdict`` / ``basis`` / ``work_kind`` columns are plain text
holding the values of ``paperz.contracts.references`` (like ``citations.sources``, no new PG
enum type).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Float, ForeignKey, Index, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.references import ReferenceCheckKind, ReferenceCheckState
from paperz.models import Base


class ReferenceCheck(Base):
    """One ambiguous reference item of one citing paper, pending (or decided) LLM check."""

    __tablename__ = "reference_checks"
    __table_args__ = (
        Index("ix_reference_checks_citing_id", "citing_id"),
        Index("ix_reference_checks_citation_id", "citation_id"),
        Index(
            "uq_reference_checks_pending_item",
            "citing_id",
            "item_key",
            unique=True,
            postgresql_where=text("state = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    citing_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    )
    citation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("citations.id", ondelete="SET NULL")
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    """A :class:`~paperz.contracts.references.ReferenceCheckKind` value."""
    state: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=ReferenceCheckState.PENDING.value
    )
    item_key: Mapped[str] = mapped_column(Text, nullable=False)
    reference_json: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    candidate_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    verdict: Mapped[str | None] = mapped_column(Text)
    basis: Mapped[str | None] = mapped_column(Text)
    """R6c: the :class:`~paperz.contracts.references.DifferentWorkBasis` the model stated for a
    ``different_work`` verdict (positive evidence; a link_check unlinks only on an allowed
    basis - see :func:`paperz.contracts.references.basis_allows_unlink`)."""
    work_kind: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # transient (never persisted; underscore names are not mapped) flags set by
    # paperz.references.checks.record_check so callers can count only rows that were actually
    # inserted / changed in the current transaction
    _created: bool = False
    _updated: bool = False

    @property
    def check_kind(self) -> ReferenceCheckKind:
        return ReferenceCheckKind(self.kind)
