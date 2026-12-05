"""Search scope and filters (design §7; planning/2026-12-04-sprint-4.md T44).

``scope=library`` uses the **Library list's resolved-only predicate** — the Library lists only
papers whose resolve step completed at least once (follow-up round R4), and unresolved papers
waiting in the queue or unexplored reference stubs are excluded. :func:`library_predicate` is
the single implementation; ``GET /papers`` (:mod:`paperz.api.papers`) calls it too, so the
library list and the default search scope can never drift apart.

:class:`SearchParams` carries the whole ``GET /search`` parameter set;
:func:`paper_predicate` builds the SQL predicate on ``papers`` that **every ranked list applies
before ranking** (so a filter never empties the page after fusion). The label / pool / type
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
from paperz.contracts.pipeline import StepName
from paperz.contracts.search import (
    PAGE_SIZE_DEFAULT,
    SearchMode,
    SearchScope,
)
from paperz.labels import service as label_service
from paperz.models.analysis import CitationClassification, CitationType
from paperz.models.papers import Citation, Paper
from paperz.models.queue import StepTiming

__all__ = [
    "SearchParams",
    "library_predicate",
    "paper_predicate",
]


async def library_predicate(session: AsyncSession) -> ColumnElement[bool]:
    """The Library list's **resolved-only** predicate on ``papers`` (R4): keep a paper whose
    **resolve step completed at least once**, or whose status has already moved past the
    queue. Shared by ``GET /papers`` (``show_unexplored=false``, the default) and
    ``GET /search`` (``scope=library``).

    The authoritative "resolve completed" signal is a ``step_timings`` row for ``resolve``:
    the runner writes one on every step commit and nothing ever deletes them, so the row
    survives the ``last_completed_step = NULL`` resets of a reprocess enqueue
    (:data:`paperz.queue.enqueue.RESET_PROGRESS_SQL`) and of the PDF re-search
    (:mod:`paperz.pipeline.pdf_research`) — a paper being re-resolved therefore does **not**
    disappear from the Library. ``last_completed_step`` itself cannot be used (both reset it)
    and a bare status check cannot either (a reprocess from ``resolve`` sets the paper back
    to ``resolving`` while it runs). The status branch keeps papers whose status is terminal
    or a post-resolve step status visible even without a timing row (e.g. papers processed
    before ``step_timings`` existed, or a run that failed after resolve); papers still
    ``queued``/``resolving`` for the first time have neither and are hidden, like the
    unexplored reference stubs.

    ``session`` is kept for the callers' signature (the predicate itself needs no runtime
    setting anymore — the old stub-hiding rule read ``exploration.max_depth`` here)."""
    resolve_done = (
        select(StepTiming.id)
        .where(StepTiming.paper_id == Paper.id, StepTiming.step == StepName.RESOLVE)
        .exists()
    )
    return or_(
        Paper.status.not_in((PaperStatus.QUEUED, PaperStatus.RESOLVING)),
        resolve_done,
    )


@dataclass(frozen=True)
class SearchParams:
    """The ``GET /search`` parameter set (the API layer fills it from the query params)."""

    q: str
    mode: SearchMode = SearchMode.HYBRID
    scope: SearchScope = SearchScope.LIBRARY
    type: str | None = None
    label_id: UUID | None = None
    pool_id: UUID | None = None
    year_from: int | None = None
    year_to: int | None = None
    status: PaperStatus | None = None
    cites: UUID | None = None
    citation_type: str | None = None
    limit: int = PAGE_SIZE_DEFAULT
    offset: int = 0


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
    ranking. With no scope/filter at all it is ``TRUE``."""
    clauses: list[ColumnElement[bool]] = []
    if params.scope is SearchScope.LIBRARY:
        clauses.append(await library_predicate(session))
    if params.type is not None:
        clauses.append(label_service.papers_type_filter(params.type))
    if params.label_id is not None:
        clauses.append(label_service.papers_label_filter(params.label_id))
    if params.pool_id is not None:
        clauses.append(label_service.papers_pool_filter(params.pool_id))
    if params.year_from is not None:
        clauses.append(Paper.year >= params.year_from)
    if params.year_to is not None:
        clauses.append(Paper.year <= params.year_to)
    if params.status is not None:
        clauses.append(Paper.status == params.status)
    if params.cites is not None:
        clauses.append(_cites_predicate(params))
    if not clauses:
        return true()
    return and_(*clauses)
