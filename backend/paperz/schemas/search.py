"""API schemas for hybrid search (design §7).

Vocabulary and limits come from the frozen ``paperz.contracts.search`` (``SearchMode``,
``SearchScope``, ``SearchMatch``, ``PassageKind``, ``RRF_K``, page sizes, ``MAX_QUERY_CHARS``,
``MAX_PASSAGES_PER_PAPER``) so the API, the engine and the frontend generated client share one
definition. The paper part of a
result reuses :class:`paperz.schemas.papers.PaperListItem` (the library row shape).
"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.search import (
    PAGE_SIZE_DEFAULT,
    PassageKind,
    SearchMatch,
    SearchMode,
)
from paperz.schemas.annotations import AuthorRef
from paperz.schemas.papers import PaperListItem

__all__ = [
    "SearchEmbeddingsBackfillRequest",
    "SearchEmbeddingsBackfillResponse",
    "SearchPassage",
    "SearchResponse",
    "SearchResult",
    "SnippetSegment",
]

#: Field docstrings become OpenAPI descriptions (the frontend codes against this contract).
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


#: Max ``passages`` per result in this response schema: the REST API returns at most
#: ``MAX_PASSAGES_PER_PAPER`` per paper, but the chat's paper-scope ``search_library`` may
#: receive more, so the schema bound is the chat's cap (kept equal to
#: ``paperz.contracts.chat.SEARCH_MAX_HITS`` without importing the chat contract here).
SEARCH_RESULT_PASSAGES_MAX = 15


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
    """One result: a paper (library-row shape), its fused score, why it matched and its matching
    passages (at most ``MAX_PASSAGES_PER_PAPER`` for the REST API; the chat's paper-scope
    ``search_library`` may receive up to ``SEARCH_MAX_HITS``)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    paper: PaperListItem
    """The matching paper, in the library-row shape."""
    score: float
    """The reciprocal-rank-fusion score (``RRF_K = 60``) over the ranked lists the mode used."""
    matched_by: list[SearchMatch]
    """Which lists matched the paper (``fulltext`` and/or ``semantic``)."""
    passages: list[SearchPassage] = Field(
        default_factory=list, max_length=SEARCH_RESULT_PASSAGES_MAX
    )
    """The paper's matching passages (chunks and/or annotations), best first — at most
    ``MAX_PASSAGES_PER_PAPER`` from the REST API, up to ``SEARCH_RESULT_PASSAGES_MAX`` for the
    chat tool (kept equal to ``paperz.contracts.chat.SEARCH_MAX_HITS``)."""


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


class SearchEmbeddingsBackfillRequest(BaseModel):
    """``POST /admin/search/embeddings`` body: cover every library paper with
    a current paper embedding.

    ``estimate_only=true`` (the default) only counts the papers and estimates the cost;
    ``estimate_only=false`` additionally enqueues one ``reprocess`` queue item per paper
    restricted to the ``embed`` analysis sub-step (``queue_items.analysis_substeps = [embed]``),
    visible in the queue — one paper at a time."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    estimate_only: bool = True
    """True: count and estimate only. False: also enqueue the reprocess items."""


class SearchEmbeddingsBackfillResponse(BaseModel):
    """``POST /admin/search/embeddings`` response (admin)."""

    model_config = _DOCSTRINGS_AS_DESCRIPTIONS

    estimate_only: bool
    """Echo of the request's flag."""
    papers: int = Field(ge=0)
    """How many library papers the action covers: papers whose paper embedding is missing or stale
    (or that have chunks without embeddings), per the shared embed currency rule."""
    estimated_calls: int = Field(ge=0)
    """Estimated ``embed`` LLM calls: one embed sub-step run per paper (the paper vector call; the
    not-yet-embedded chunks ride along in the same run, batched). 0 when ``papers`` is 0."""
    estimated_tokens: int = Field(ge=0)
    """Approximate input tokens the backfill will embed (title + abstract + tldr per paper, plus
    the unembedded chunk texts)."""
    estimated_cost_usd: float | None = None
    """Estimated cost: the observed per-input-token price of ``embed`` calls in ``llm_usage`` when
    available, else LiteLLM's price for the embed model; ``None`` only when no price is known."""
    basis: str | None = None
    """How the estimate was computed."""
    enqueued: int | None = None
    """Set when ``estimate_only=false``: how many queue items were enqueued (papers that already
    have an open queue item are skipped)."""
