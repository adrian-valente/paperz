"""Figure and table captions (sprint 7, lane F1; migration 0027).

``paper_figures`` holds one row per ``<figure>`` (``kind = "figure"``) and
``<figure type="table">`` (``kind = "table"``) of a parsed paper, in document order:
``label`` (the ``<label>`` or the number in the head), the whitespace-normalized ``figDesc``
caption, the page of the caption sentences, and ``bbox`` — the union of the caption boxes on
that page (a figure has no coordinates of its own; paperz asks GROBID for ``s``/``ref``/``head``
only), as JSONB ``{"page": int, "x": float, "y": float, "w": float, "h": float}``.

Producer: the parse step (``paperz.pipeline.steps.parse``) **replaces** a paper's rows in the
same transaction as its sections, so a re-parse is idempotent; the
``paperz.devtools.backfill_figures`` devtool re-creates them from the stored TEI. Consumer: the
``get_figures`` chat tool (``paperz.chat.tools.figures``).

``kind`` is plain text with a check constraint (``figure``/``table``), not a PG enum.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.models import Base


class PaperFigure(Base):
    """One figure or table caption of a parsed paper. Unique per ``(paper_id, ordinal)`` so a
    re-parse can replace the set idempotently (the parse step deletes the paper's rows first)."""

    __tablename__ = "paper_figures"
    __table_args__ = (
        Index("uq_paper_figures_paper_ordinal", "paper_id", "ordinal", unique=True),
        Index("ix_paper_figures_paper_kind", "paper_id", "kind"),
        CheckConstraint("kind IN ('figure', 'table')", name="kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    ordinal: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    label: Mapped[str | None] = mapped_column(Text)
    caption: Mapped[str | None] = mapped_column(Text)
    page: Mapped[int | None] = mapped_column(Integer)
    bbox: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
