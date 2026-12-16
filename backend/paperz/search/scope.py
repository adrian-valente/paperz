"""Search scope and filters (design §7).

Search is **library-only** (sprint 6, library model): every ranked list applies the **Library
predicate** — the library papers the user added (``papers.in_library``;
:func:`paperz.library.library_predicate`) — whatever the requested ``scope``, so references
(papers created from a reference list) never appear in search results, in any mode or filter.
The Library list applies the same predicate, so the library list and search can never drift
apart.

:class:`SearchParams` carries the whole ``GET /search`` parameter set;
:func:`paper_predicate` builds the SQL predicate on ``papers`` that **every ranked list applies
before ranking** (so a filter never empties the page after fusion). The label / type
filters go through :mod:`paperz.labels.service` (the effective-label rule of
:mod:`paperz.labels.effective`); ``cites`` + ``citation_type`` uses the effective citation type
of the edge (a ``human`` classification row wins over the ``llm`` rows, like the citations API's
``types`` semantics but per-edge effective, see :func:`paperz.admin.outputs.edge_classifications`).
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from paperz.contracts.domain import ClassificationSource, PaperStatus
from paperz.contracts.search import (
    MAX_PASSAGES_PER_PAPER,
    PAGE_SIZE_DEFAULT,
    SearchMode,
    SearchScope,
)
from paperz.labels import service as label_service
from paperz.library import library_predicate
from paperz.models.analysis import CitationClassification, CitationType
from paperz.models.papers import Citation, Paper

__all__ = [
    "SearchParams",
    "library_predicate",
    "paper_predicate",
]


@dataclass(frozen=True)
class SearchParams:
    """The ``GET /search`` parameter set (the API layer fills it from the query params).

    ``paper_id`` (sprint 7, the chat's paper-scope ``search_library``) restricts the search to
    one paper; ``max_passages`` lifts the per-paper passage cap for that call. Both default to
    the previous behaviour, so the REST callers are unaffected."""

    q: str
    mode: SearchMode = SearchMode.HYBRID
    scope: SearchScope = SearchScope.LIBRARY
    type: str | None = None
    label_id: UUID | None = None
    year_from: int | None = None
    year_to: int | None = None
    status: PaperStatus | None = None
    cites: UUID | None = None
    citation_type: str | None = None
    limit: int = PAGE_SIZE_DEFAULT
    offset: int = 0
    paper_id: UUID | None = None
    """Restrict every ranked list to this one paper (applied before ranking, like the other
    filters), so the paper cannot be crowded out of a library-wide top-N."""
    max_passages: int = MAX_PASSAGES_PER_PAPER
    """Per-paper passage cap of this call (default ``MAX_PASSAGES_PER_PAPER``)."""


def _cites_predicate(params: SearchParams) -> ColumnElement[bool]:
    """``cites`` (+ optional ``citation_type``): the paper cites ``cites``
    (``citations.citing_id = paper, cited_id = cites``), optionally only through an edge whose
    **effective** citation type is ``citation_type`` — a ``human`` classification row on the edge
    wins over its ``llm`` rows entirely (the same rule as the edge's ``types`` in the citations
    API, :func:`paperz.admin.outputs.edge_classifications`)."""
    assert params.cites is not None
    edge = (
        select(1)
        .select_from(Citation)
        .where(Citation.citing_id == Paper.id, Citation.cited_id == params.cites)
    )
    if params.citation_type is not None:
        human_exists = (
            select(1)
            .select_from(CitationClassification)
            .where(
                CitationClassification.citation_id == Citation.id,
                CitationClassification.source == ClassificationSource.HUMAN,
            )
            .exists()
        )
        edge = edge.where(
            select(1)
            .select_from(CitationClassification)
            .join(CitationType, CitationType.id == CitationClassification.citation_type_id)
            .where(
                CitationClassification.citation_id == Citation.id,
                CitationType.key == params.citation_type,
                or_(
                    CitationClassification.source == ClassificationSource.HUMAN,
                    ~human_exists,
                ),
            )
            .exists()
        )
    return edge.exists()


async def paper_predicate(session: AsyncSession, params: SearchParams) -> ColumnElement[bool]:
    """The combined scope + filter predicate on ``papers``, applied by every ranked list before
    ranking. The **library predicate always applies** (search is library-only, whatever the
    ``scope`` parameter says); with no further filter the predicate is exactly that. The other
    clauses compose on top."""
    clauses: list[ColumnElement[bool]] = [await library_predicate(session)]
    if params.type is not None:
        clauses.append(label_service.papers_type_filter(params.type))
    if params.label_id is not None:
        clauses.append(label_service.papers_label_filter(params.label_id))
    if params.year_from is not None:
        clauses.append(Paper.year >= params.year_from)
    if params.year_to is not None:
        clauses.append(Paper.year <= params.year_to)
    if params.status is not None:
        clauses.append(Paper.status == params.status)
    if params.cites is not None:
        clauses.append(_cites_predicate(params))
    if params.paper_id is not None:
        clauses.append(Paper.id == params.paper_id)
    if not clauses:
        return true()
    return and_(*clauses)
