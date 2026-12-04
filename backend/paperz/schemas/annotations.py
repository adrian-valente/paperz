"""API schemas for PDF annotations (design §4.6, §9.3; planning/2026-12-04-sprint-4.md).

The API contract for T40; T45 implements the routes. Geometry and limits come from the frozen
``paperz.contracts.annotations`` (``NormalizedRect``, ``AnnotationColor``, ``MAX_RECTS``,
``MAX_QUOTE_CHARS``, ``MAX_NOTE_CHARS``) so the API, the schema and the frontend generated client
share one definition.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.annotations import (
    MAX_NOTE_CHARS,
    MAX_QUOTE_CHARS,
    MAX_RECTS,
    AnnotationColor,
    NormalizedRect,
)

__all__ = [
    "AnnotationCreate",
    "AnnotationOut",
    "AnnotationUpdate",
    "AuthorRef",
    "PaperAnnotationsResponse",
]

#: Field docstrings become OpenAPI descriptions (the frontend agents code against this contract).
_DOCSTRINGS_AS_DESCRIPTIONS = ConfigDict(use_attribute_docstrings=True)


class AuthorRef(BaseModel):
    """The annotation's author, as shown next to it (``users`` row)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    id: UUID
    """The ``users`` row id."""
    name: str
    """Display name."""


class AnnotationOut(BaseModel):
    """One annotation (``annotations`` row joined with its author)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    id: UUID
    """The ``annotations`` row id."""
    paper_id: UUID
    """The paper the annotation is on."""
    artifact_id: UUID
    """The stored PDF the highlight was made on; annotations on a replaced PDF are listed (in
    ``PaperAnnotationsResponse.other_pdfs``) but not drawn in the reader."""
    page: int
    """1-based page of that PDF."""
    rects: list[NormalizedRect]
    """Normalized to the page box at rotation 0 (origin top-left); one rect per highlighted
    line usually. Zoom-independent."""
    quote: str
    """The highlighted text."""
    note_md: str | None
    """The optional note (Markdown); ``None`` when the highlight has no note."""
    color: AnnotationColor
    """The highlight color."""
    author: AuthorRef
    """Who wrote the annotation."""
    created_at: datetime
    """When the annotation was created."""
    updated_at: datetime
    """When it was last edited."""
    can_edit: bool
    """True when the caller may edit this annotation (its author; T45 computes it)."""
    can_delete: bool
    """True when the caller may delete it (its author or an admin; T45 computes it)."""


class AnnotationCreate(BaseModel):
    """``POST /papers/{paper_id}/annotations`` body: a new highlight on the paper's PDF."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    artifact_id: UUID
    """The stored PDF artifact the highlight is on (must belong to the paper)."""
    page: int = Field(ge=1)
    """1-based page of that PDF."""
    rects: list[NormalizedRect] = Field(min_length=1, max_length=MAX_RECTS)
    """The highlight rectangles, normalized to the page box at rotation 0."""
    quote: str = Field(min_length=1, max_length=MAX_QUOTE_CHARS)
    """The highlighted text."""
    note_md: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    """Optional note (Markdown); omitted or ``null`` for a plain highlight."""
    color: AnnotationColor = AnnotationColor.YELLOW
    """The highlight color (``yellow`` by default)."""


class AnnotationUpdate(BaseModel):
    """``PATCH /annotations/{id}`` body. Only the annotation's author may patch it (T45).

    Fields are optional; an **explicit ``null`` for ``note_md`` clears the note** — distinguish
    "absent" from "null" with ``model_fields_set`` (T45 only changes the fields the request
    actually carries)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    note_md: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)
    """The new note; an explicit ``null`` clears it, an absent field leaves it unchanged."""
    color: AnnotationColor | None = None
    """The new highlight color; absent leaves it unchanged."""


class PaperAnnotationsResponse(BaseModel):
    """``GET /papers/{paper_id}/annotations``: the paper's annotations, grouped by PDF.

    ``current`` holds the annotations on the paper's **current PDF** (the stored PDF the reader
    opens — T45 picks it like the parse step picks the PDF it parses,
    :func:`paperz.pipeline.steps.parse.select_pdf_artifact`); ``other_pdfs`` the annotations left
    on replaced PDFs (listed with quote + page, not drawn). ``current_artifact_id`` is ``None``
    when the paper has no stored PDF."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    current_artifact_id: UUID | None
    """The artifact id of the current PDF (``None`` when the paper has no stored PDF)."""
    current: list[AnnotationOut] = Field(default_factory=list)
    """Annotations on the current PDF (drawn in the reader)."""
    other_pdfs: list[AnnotationOut] = Field(default_factory=list)
    """Annotations on replaced PDFs (listed with quote + page, not drawn)."""
