"""Hybrid search vocabulary (design §7; planning/2026-12-04-sprint-4.md).

Shared by T40 (API contract), T44 (search engine) and T46 (search UI). The search fuses five ranked
lists -- paper full text (``papers.search_tsv``), chunk full text, annotation full text, paper
vectors and chunk vectors -- with reciprocal rank fusion and groups the hits by paper.
"""

from enum import StrEnum

__all__ = [
    "MAX_PASSAGES_PER_PAPER",
    "MAX_QUERY_CHARS",
    "PAGE_SIZE_DEFAULT",
    "PAGE_SIZE_MAX",
    "QUERY_EMBEDDING_TIMEOUT_S",
    "RANKED_LIST_DEPTH",
    "RRF_K",
    "PassageKind",
    "SearchMatch",
    "SearchMode",
    "SearchScope",
]


class SearchMode(StrEnum):
    """Which ranked lists a search uses."""

    HYBRID = "hybrid"
    """Full-text and semantic lists fused with RRF (the default)."""
    FULLTEXT = "fulltext"
    """Full-text lists only; no embedding call."""
    SEMANTIC = "semantic"
    """Vector lists only (needs the query embedding)."""


class SearchScope(StrEnum):
    """Which papers a search covers."""

    LIBRARY = "library"
    """The Library list's papers: unexplored reference stubs (status ``queued``, never processed)
    are excluded, with the same predicate as ``GET /papers`` (the default)."""
    ALL = "all"
    """Every paper, unexplored stubs included (they are mostly title-only)."""


class SearchMatch(StrEnum):
    """Why a paper matched (a result can carry both)."""

    FULLTEXT = "fulltext"
    SEMANTIC = "semantic"


class PassageKind(StrEnum):
    """What a result passage is."""

    CHUNK = "chunk"
    """A ~500-token passage of the parsed PDF, with its page range."""
    ANNOTATION = "annotation"
    """A team annotation (quote + note) on the paper's PDF."""


RRF_K = 60
"""Reciprocal rank fusion constant: ``score = sum(1 / (RRF_K + rank))`` over the lists."""

RANKED_LIST_DEPTH = 200
"""How many candidates each ranked list contributes before fusion."""

PAGE_SIZE_DEFAULT = 20
PAGE_SIZE_MAX = 50
MAX_PASSAGES_PER_PAPER = 3
MAX_QUERY_CHARS = 300

QUERY_EMBEDDING_TIMEOUT_S = 3.0
"""Budget for the synchronous query embedding. Past it (or on ``LlmUnavailable``) a hybrid search
falls back to full text and flags the response as degraded."""
