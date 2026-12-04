"""API schemas for hybrid search (design §7; planning/2026-12-04-sprint-4.md).

The API contract for T40; T44 implements ``GET /search``. Vocabulary and limits come from the
frozen ``paperz.contracts.search`` (``SearchMode``, ``SearchScope``, ``SearchMatch``,
``PassageKind``, ``RRF_K``, page sizes, ``MAX_QUERY_CHARS``, ``MAX_PASSAGES_PER_PAPER``) so the
API, the engine and the frontend generated client share one definition. The paper part of a
result reuses :class:`paperz.schemas.papers.PaperListItem` (the library row shape).
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.search import (
    MAX_PASSAGES_PER_PAPER,
    PAGE_SIZE_DEFAULT,
    PassageKind,
    SearchMatch,
    SearchMode,
)
from paperz.schemas.annotations import AuthorRef
from paperz.schemas.papers import PaperListItem

__all__ = [
    "SearchPassage",
    "SearchResponse",
    "SearchResult",
    "SnippetSegment",
]

#: Field docstrings become OpenAPI descriptions (the frontend agents code against this contract).
_DOCSTRINGS_AS_DESCRIPTIONS = ConfigDict(use_attribute_docstrings=True)


class SnippetSegment(BaseModel):
    """One piece of a highlighted snippet: ``match`` marks the pieces the query matched.

    Snippets are returned as segments, **never HTML** — the frontend renders ``match`` pieces
    with ``<mark>`` itself."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    text: str
    """The snippet piece's text."""
    match: bool
    """True when this piece is part of the query match (rendered with ``<mark>``)."""


class SearchPassage(BaseModel):
    """One matching passage of a result paper: a parsed-PDF chunk (with its page range) or a
    team annotation (with its author and color)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    kind: PassageKind
    """What the passage is: a parsed-PDF ``chunk`` or an ``annotation``."""
    chunk_id: UUID | None = None
    """Set when ``kind == chunk``: the ``chunks`` row the passage is."""
    annotation_id: UUID | None = None
    """Set when ``kind == annotation``: the ``annotations`` row the passage is."""
    page_from: int | None = None
    """1-based first page of the passage (chunk page range, or the annotation's page)."""
    page_to: int | None = None
    """1-based last page of the passage (equal to ``page_from`` for annotations)."""
    snippet: list[SnippetSegment]
    """The matching text, split into matched/unmatched segments."""
    author: AuthorRef | None = None
    """Annotations only: who wrote the annotation."""
    color: AnnotationColor | None = None
    """Annotations only: the highlight color."""


class SearchResult(BaseModel):
    """One result: a paper (library-row shape), its fused score, why it matched and up to
    ``MAX_PASSAGES_PER_PAPER`` matching passages."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    paper: PaperListItem
    """The matching paper, in the library-row shape."""
    score: float
    """The reciprocal-rank-fusion score (``RRF_K = 60``) over the ranked lists the mode used."""
    matched_by: list[SearchMatch]
    """Which lists matched the paper (``fulltext`` and/or ``semantic``)."""
    passages: list[SearchPassage] = Field(default_factory=list, max_length=MAX_PASSAGES_PER_PAPER)
    """The paper's matching passages (chunks and/or annotations), best first, at most
    ``MAX_PASSAGES_PER_PAPER``."""


class SearchResponse(BaseModel):
    """``GET /search`` response: offset-paginated results grouped by paper."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    results: list[SearchResult]
    """This page of results, best first."""
    total: int
    """Total number of matching papers (before pagination)."""
    limit: int = PAGE_SIZE_DEFAULT
    """The page size used (``PAGE_SIZE_DEFAULT`` .. ``PAGE_SIZE_MAX``)."""
    offset: int = 0
    """The offset used (results start at this many papers in)."""
    mode_used: SearchMode
    """The mode actually run; a hybrid search that fell back to full text reports
    ``fulltext`` here."""
    degraded: str | None = None
    """When the semantic part could not run (no embedding key, provider down, timeout past
    ``QUERY_EMBEDDING_TIMEOUT_S``), a human-readable notice; the search then ran full text
    only."""
