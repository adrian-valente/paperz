"""PDF annotations (design §4.6, §9.3; planning/2026-12-04-sprint-4.md T40).

Created by T40 (migration 0016). An annotation is a highlight (optionally with a note) a user put
on one page of one stored PDF of a paper. Geometry: ``page`` (1-based) plus ``rects``, normalized
to that page's box at rotation 0 (``x0, y0, x1, y1`` in ``[0, 1]``, origin top-left, see
:class:`paperz.contracts.annotations.NormalizedRect`) — zoom-independent, and bound to the PDF
``artifact`` the highlight was made on (annotations on a replaced PDF are listed but not drawn).

Visibility and editing are T45's business (the whole team sees every annotation; only the author
edits; the author or an admin deletes); this module only defines the table. ``user_id`` is NOT
NULL — every annotation has an author — and cascades, like ``paper_id`` and ``artifact_id``.

``tsv`` is a **generated** column (``to_tsvector('english', quote || ' ' || note)``, STORED) with
a GIN index, so annotation full-text search (T44) needs no application-side maintenance.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.annotations import (
    MAX_NOTE_CHARS,
    MAX_QUOTE_CHARS,
    AnnotationColor,
)
from paperz.models import Base
from paperz.models.enums import annotation_color


class Annotation(Base):
    """design §4.6 ``annotations``: one highlight (+ optional note) on one page of one PDF.

    Constraint names are explicit so the model and migration 0016 agree (the metadata naming
    convention renders ``ck_annotations_<name>``)."""

    __tablename__ = "annotations"
    __table_args__ = (
        CheckConstraint("page >= 1", name="page_positive"),
        CheckConstraint(
            "jsonb_typeof(rects) = 'array' AND jsonb_array_length(rects) > 0",
            name="rects_non_empty_array",
        ),
        CheckConstraint(f"char_length(quote) <= {MAX_QUOTE_CHARS}", name="quote_length"),
        CheckConstraint(
            f"note_md IS NULL OR char_length(note_md) <= {MAX_NOTE_CHARS}", name="note_length"
        ),
        # The reader sidebar lists a paper's annotations by page; T45 groups them by artifact.
        Index("ix_annotations_paper_page", "paper_id", "page"),
        Index("ix_annotations_artifact_id", "artifact_id"),
        # Full-text search over quote + note (generated column, see the module docstring).
        Index("ix_annotations_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artifacts.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    page: Mapped[int] = mapped_column(Integer)
    #: A list of ``NormalizedRect`` dicts (``{"x0": ..., "y0": ..., "x1": ..., "y1": ...}``); a
    #: text highlight usually has one rect per line. Stored as plain JSON so the API contract
    #: (:mod:`paperz.schemas.annotations`) can validate it with the frozen ``NormalizedRect``.
    rects: Mapped[list[dict[str, float]]] = mapped_column(JSONB)
    quote: Mapped[str] = mapped_column(Text)
    note_md: Mapped[str | None] = mapped_column(Text)
    color: Mapped[AnnotationColor] = mapped_column(
        annotation_color, server_default=AnnotationColor.YELLOW.value
    )
    # Generated in SQL (migration 0016): to_tsvector('english', coalesce(quote,'') || ' ' ||
    # coalesce(note_md,'')). TSVECTOR has no Python type, hence Mapped[Any] like Chunk.tsv.
    tsv: Mapped[Any] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('english'::regconfig, coalesce(quote, '') || ' ' || "
            "coalesce(note_md, ''))",
            persisted=True,
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
