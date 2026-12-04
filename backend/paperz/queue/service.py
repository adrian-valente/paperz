"""Queue service for the API (T8b): overview, controls and ETA (design §6.7, §11).

All functions take the caller's ``AsyncSession`` and run **inside the caller's transaction**;
T8b commits (or rolls back on error). Every state change publishes the matching
``paperz_events`` event on the same transaction, so events are delivered exactly when the
change commits.

``get_overview`` returns the :class:`~paperz.schemas.queue.QueueOverview` model 1:1.
"""

from datetime import datetime
from statistics import median
from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemState,
    SourceName,
)
from paperz.contracts.events import (
    ExplorationRunChanged,
    QueueItemChanged,
    QueueStateChanged,
)
from paperz.contracts.repos import CircuitBreakerRepo
from paperz.core.ratelimit import RATE_LIMITS
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, QueueState
from paperz.queue.events import PgEventPublisher
from paperz.schemas.papers import AuthorOut, PaperListItem
from paperz.schemas.queue import (
    PausedSource,
    QueueCounts,
    QueueItemView,
    QueueOverview,
)

#: Non-terminal item states (the partial unique index covers the same set).
OPEN_STATES = (QueueItemState.QUEUED, QueueItemState.RUNNING, QueueItemState.PARKED)

#: The external sources that have a client (and therefore a circuit breaker), from T3's rate
#: limit table — used to list ``paused_sources`` in the overview.
SOURCE_CLIENTS: tuple[SourceName, ...] = tuple(RATE_LIMITS)

#: Fallback ETA before any ``step_timings`` exist (design §6.7): 60 s per paper with a PDF,
#: 3 s per paper without one.
FALLBACK_ETA_PDF_S = 60.0
FALLBACK_ETA_NO_PDF_S = 3.0

#: ETA looks at the last N papers that have step timings (design §6.7: "the last 200 papers").
ETA_TIMING_PAPERS = 200

#: How many queued items ``get_overview`` returns (design §6.7: "the next N items"; the UI
#: shows 50).
NEXT_ITEMS_LIMIT = 50


async def _db_now(session: AsyncSession) -> datetime:
    """The database clock — the same clock the claim/recovery SQL compares against."""
    now: datetime = (await session.execute(text("SELECT now()"))).scalar_one()
    return now


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------


def list_item(paper: Paper, authors: list[Author], *, citing_count: int = 0) -> PaperListItem:
    """The :class:`PaperListItem` view of one paper row (shared with the papers API, T8b)."""
    author_outs = [
        AuthorOut(id=a.id, name=a.name, s2_author_id=a.s2_author_id, orcid=a.orcid) for a in authors
    ]
    return PaperListItem(
        id=paper.id,
        title=paper.title,
        authors=author_outs,
        year=paper.year,
        venue=paper.venue,
        status=paper.status,
        pdf_status=paper.pdf_status,
        is_seed=paper.is_seed,
        min_depth=paper.min_depth,
        citation_key=paper.citation_key,
        citing_count=citing_count,
        pdf_searched_at=paper.pdf_searched_at,
        created_at=paper.created_at,
    )


async def authors_by_paper(
    session: AsyncSession, paper_ids: list[UUID]
) -> dict[UUID, list[Author]]:
    result = await session.execute(
        select(PaperAuthor, Author)
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(PaperAuthor.paper_id.in_(paper_ids))
        .order_by(PaperAuthor.paper_id, PaperAuthor.position)
    )
    by_paper: dict[UUID, list[Author]] = {}
    for paper_author, author in result.all():
        by_paper.setdefault(paper_author.paper_id, []).append(author)
    return by_paper


async def citing_counts(session: AsyncSession, paper_ids: list[UUID]) -> dict[UUID, int]:
    """How many in-library papers cite each of ``paper_ids`` (``citations.cited_id`` rows),
    in one query — the ``citing_count`` of list items (T10's needs-PDF page sorts by it)."""
    if not paper_ids:
        return {}
    rows = await session.execute(
        select(Citation.cited_id, func.count())
        .where(Citation.cited_id.in_(paper_ids))
        .group_by(Citation.cited_id)
    )
    # ``IN`` never matches NULL cited_id rows, so every key is a real paper id.
    return {cast(UUID, cited_id): int(count) for cited_id, count in rows.all()}


async def _item_view(
    session: AsyncSession,
    item: QueueItem,
    *,
    authors_map: dict[UUID, list[Author]] | None = None,
    paper: Paper | None = None,
    position: int | None = None,
    citing_count: int = 0,
) -> QueueItemView:
    if paper is None:
        paper = (await session.execute(select(Paper).where(Paper.id == item.paper_id))).scalar_one()
    if authors_map is None:
        authors_map = await authors_by_paper(session, [item.paper_id])
    authors = authors_map
    return QueueItemView(
        id=item.id,
        paper=list_item(paper, authors.get(item.paper_id, []), citing_count=citing_count),
        kind=item.kind,
        state=item.state,
        priority=item.priority,
        depth=item.depth,
        current_step=item.current_step.value if item.current_step is not None else None,
        attempts=item.attempts,
        last_error=item.last_error,
        position=position,
        exploration_run_id=item.exploration_run_id,
        enqueued_by=item.enqueued_by,
        enqueued_at=item.enqueued_at,
        started_at=item.started_at,
        finished_at=item.finished_at,
    )


#: Filter shared by the overview's "next" list and the dispatcher's claim, so what the UI shows
#: as next is what the dispatcher will pick (paused/cancelled runs and backed-off items skipped).
_CLAIMABLE_QUEUED_SQL = """
    qi.state = 'queued'
      AND (qi.exploration_run_id IS NULL OR er.state = 'active')
      AND (qi.not_before IS NULL OR qi.not_before <= now())
"""


async def position_of(session: AsyncSession, item: QueueItem) -> int | None:
    """The 1-based claim position of a ``queued`` item among the claimable items, or ``None``
    when the item is not claimable right now (its run is paused/cancelled, or it is in retry
    backoff) — the same filter the dispatcher's claim uses."""
    row = (
        await session.execute(
            text(
                f"""
                WITH ranked AS (
                    SELECT qi.id,
                           row_number() OVER (
                               ORDER BY qi.priority DESC, qi.depth ASC, qi.enqueued_at ASC
                           ) AS position
                    FROM queue_items qi
                    LEFT JOIN exploration_runs er ON er.id = qi.exploration_run_id
                    WHERE {_CLAIMABLE_QUEUED_SQL}
                )
                SELECT position FROM ranked WHERE id = :item_id
                """
            ),
            {"item_id": item.id},
        )
    ).first()
    return None if row is None else int(row.position)


async def get_item_view(session: AsyncSession, item_id: UUID) -> QueueItemView:
    """The :class:`QueueItemView` of one item (``PATCH /queue/items/{id}``'s response).

    Raises ``LookupError`` for an unknown id (the API maps it to 404). The item's ``position``
    is its 1-based claim position when it is queued and claimable, else ``None``.
    """
    item = (
        await session.execute(select(QueueItem).where(QueueItem.id == item_id))
    ).scalar_one_or_none()
    if item is None:
        raise LookupError(f"queue item {item_id} not found")
    position = await position_of(session, item) if item.state == QueueItemState.QUEUED else None
    counts = await citing_counts(session, [item.paper_id])
    return await _item_view(
        session, item, position=position, citing_count=counts.get(item.paper_id, 0)
    )


async def _load_items(session: AsyncSession, rows: list[Any]) -> list[QueueItemView]:
    """Build views for ``(item_id, position)`` rows, batch-loading papers, authors and
    citing counts."""
    if not rows:
        return []
    items = (
        (await session.execute(select(QueueItem).where(QueueItem.id.in_([row.id for row in rows]))))
        .scalars()
        .all()
    )
    by_id = {item.id: item for item in items}
    papers = (
        (await session.execute(select(Paper).where(Paper.id.in_({i.paper_id for i in items}))))
        .scalars()
        .all()
    )
    paper_by_id = {p.id: p for p in papers}
    authors = await authors_by_paper(session, [p.id for p in papers])
    counts = await citing_counts(session, [p.id for p in papers])
    return [
        await _item_view(
            session,
            by_id[row.id],
            authors_map=authors,
            paper=paper_by_id[by_id[row.id].paper_id],
            position=row.position,
            citing_count=counts.get(by_id[row.id].paper_id, 0),
        )
        for row in rows
    ]


async def _next_items(session: AsyncSession, limit: int) -> list[QueueItemView]:
    """The next ``limit`` claimable queued items in claim order (1-based positions), followed by
    the ``parked`` items (claim order) and the ``failed`` items (most recent first) — the queue
    view shows the latter two in the same table, with resume/retry actions (T11).

    The queued part uses the same filter and order as the dispatcher's claim (design §6.7), so
    what the UI shows as "next" is what the dispatcher will pick: items of paused/cancelled
    exploration runs and items whose ``not_before`` (retry backoff / defer) is in the future are
    skipped.
    """
    queued_rows = (
        await session.execute(
            text(
                f"""
                SELECT qi.id, row_number() OVER (
                    ORDER BY qi.priority DESC, qi.depth ASC, qi.enqueued_at ASC
                ) AS position
                FROM queue_items qi
                LEFT JOIN exploration_runs er ON er.id = qi.exploration_run_id
                WHERE {_CLAIMABLE_QUEUED_SQL}
                ORDER BY position
                LIMIT :limit
                """
            ),
            {"limit": limit},
        )
    ).all()
    parked_rows = (
        await session.execute(
            text(
                """
                SELECT qi.id, NULL AS position
                FROM queue_items qi
                WHERE qi.state = 'parked'
                ORDER BY qi.priority DESC, qi.depth ASC, qi.enqueued_at ASC
                LIMIT :limit
                """
            ),
            {"limit": limit},
        )
    ).all()
    failed_rows = (
        await session.execute(
            text(
                """
                SELECT qi.id, NULL AS position
                FROM queue_items qi
                WHERE qi.state = 'failed'
                ORDER BY qi.finished_at DESC NULLS LAST, qi.enqueued_at ASC
                LIMIT :limit
                """
            ),
            {"limit": limit},
        )
    ).all()
    return await _load_items(session, [*queued_rows, *parked_rows, *failed_rows])


async def _paused_sources(breaker: CircuitBreakerRepo | None) -> list[PausedSource]:
    """Open circuit breakers (design §6.2) for every source that has a client, read through the
    ``CircuitBreakerRepo`` (T3b's Postgres implementation stores them in its own
    ``source_breakers`` table). ``None`` (breaker not wired) means no pauses are reported."""
    if breaker is None:
        return []
    paused: list[PausedSource] = []
    for source in SOURCE_CLIENTS:
        until = await breaker.open_until(source)
        if until is not None:
            paused.append(PausedSource(source=source, until=until))
    return paused


# ---------------------------------------------------------------------------
# ETA (design §6.7)
# ---------------------------------------------------------------------------


async def compute_eta_seconds(session: AsyncSession) -> float | None:
    """Estimated remaining seconds for all pending (queued) items.

    Per pending item: the median per-paper duration from ``step_timings`` over the last 200
    papers, split by whether the paper ended in ``needs_pdf`` and weighted by the observed
    ``needs_pdf`` rate. Before any timings exist: 60 s per paper with a PDF, 3 s without.
    """
    pending = int(
        (
            await session.execute(
                select(func.count())
                .select_from(QueueItem)
                .where(QueueItem.state == QueueItemState.QUEUED)
            )
        ).scalar_one()
    )
    if pending == 0:
        return 0.0

    timing_rows = (
        await session.execute(
            text(
                """
                SELECT p.id, p.status, COALESCE(SUM(t.duration_ms), 0) AS total_ms,
                       MAX(t.created_at) AS last_timing_at
                FROM step_timings t
                JOIN papers p ON p.id = t.paper_id
                GROUP BY p.id, p.status
                ORDER BY last_timing_at DESC
                LIMIT :limit
                """
            ),
            {"limit": ETA_TIMING_PAPERS},
        )
    ).all()
    if not timing_rows:
        # Fallback: 60 s per PDF paper, 3 s per no-PDF paper.
        pdf_rows = (
            await session.execute(
                select(Paper.pdf_status, func.count())
                .join(QueueItem, QueueItem.paper_id == Paper.id)
                .where(QueueItem.state == QueueItemState.QUEUED)
                .group_by(Paper.pdf_status)
            )
        ).all()
        eta = 0.0
        for pdf_status, count in pdf_rows:
            per_paper = (
                FALLBACK_ETA_PDF_S
                if pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED)
                else FALLBACK_ETA_NO_PDF_S
            )
            eta += per_paper * int(count)
        return eta

    needs_pdf = [row for row in timing_rows if row.status == PaperStatus.NEEDS_PDF]
    others = [row for row in timing_rows if row.status != PaperStatus.NEEDS_PDF]
    rate = len(needs_pdf) / len(timing_rows)
    med_needs_pdf = median(float(row.total_ms) for row in needs_pdf) if needs_pdf else None
    med_other = median(float(row.total_ms) for row in others) if others else None
    if med_needs_pdf is None:
        per_paper_ms = med_other
    elif med_other is None:
        per_paper_ms = med_needs_pdf
    else:
        per_paper_ms = rate * med_needs_pdf + (1.0 - rate) * med_other
    assert per_paper_ms is not None
    eta_s: float = pending * per_paper_ms / 1000.0
    return eta_s


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


async def get_overview(
    session: AsyncSession,
    *,
    breaker: CircuitBreakerRepo | None = None,
    next_n: int = NEXT_ITEMS_LIMIT,
) -> QueueOverview:
    """:class:`~paperz.schemas.queue.QueueOverview` for ``GET /queue``.

    ``breaker`` is the ``CircuitBreakerRepo`` used to list ``paused_sources`` (T8b passes T3b's
    Postgres implementation; ``None`` reports no pauses). ``by_state`` counts items in every
    state (the UI shows failed/done counts too); ``by_depth`` counts the non-terminal items
    (the pending work) by depth.
    """
    qs = (await session.execute(select(QueueState))).scalar_one()
    running_row = (
        await session.execute(
            select(QueueItem)
            .where(QueueItem.state == QueueItemState.RUNNING)
            .order_by(QueueItem.started_at.asc().nulls_first())
            .limit(1)
        )
    ).scalar_one_or_none()
    if running_row is not None:
        running_counts = await citing_counts(session, [running_row.paper_id])
        running = await _item_view(
            session, running_row, citing_count=running_counts.get(running_row.paper_id, 0)
        )
    else:
        running = None

    by_state: dict[QueueItemState, int] = {}
    for state, count in (
        await session.execute(select(QueueItem.state, func.count()).group_by(QueueItem.state))
    ).all():
        by_state[state] = count
    by_depth: dict[int, int] = {}
    for depth, count in (
        await session.execute(
            select(QueueItem.depth, func.count())
            .where(QueueItem.state.in_(OPEN_STATES))
            .group_by(QueueItem.depth)
        )
    ).all():
        by_depth[depth] = count

    return QueueOverview(
        paused=qs.paused,
        paused_reason=qs.paused_reason,
        concurrency=qs.concurrency,
        running=running,
        counts=QueueCounts(by_state=by_state, by_depth=by_depth),
        next_items=await _next_items(session, next_n),
        eta_seconds=await compute_eta_seconds(session),
        paused_sources=await _paused_sources(breaker),
    )


# ---------------------------------------------------------------------------
# Global controls
# ---------------------------------------------------------------------------


async def pause(
    session: AsyncSession, *, reason: str | None = None, by: UUID | None = None
) -> QueueState:
    """Pause claiming. The running item finishes its current step, then goes back to queued."""
    qs = (await session.execute(select(QueueState).with_for_update())).scalar_one()
    qs.paused = True
    qs.paused_reason = reason
    qs.updated_by = by
    await PgEventPublisher(session)(
        QueueStateChanged(paused=True, concurrency=qs.concurrency, reason=reason)
    )
    return qs


async def resume(session: AsyncSession, *, by: UUID | None = None) -> QueueState:
    """Resume claiming."""
    qs = (await session.execute(select(QueueState).with_for_update())).scalar_one()
    qs.paused = False
    qs.paused_reason = None
    qs.updated_by = by
    await PgEventPublisher(session)(
        QueueStateChanged(paused=False, concurrency=qs.concurrency, reason=None)
    )
    return qs


async def _locked_item(session: AsyncSession, item_id: UUID) -> QueueItem:
    item = (
        await session.execute(select(QueueItem).where(QueueItem.id == item_id).with_for_update())
    ).scalar_one_or_none()
    if item is None:
        raise LookupError(f"queue item {item_id} not found")
    return item


async def bump(session: AsyncSession, item_id: UUID, *, by: UUID | None = None) -> QueueItem:
    """Move a non-terminal item to the top of the queue (priority above all others)."""
    item = await _locked_item(session, item_id)
    if item.state.is_terminal:
        raise ValueError(f"cannot bump a {item.state.value} item")
    max_priority = (
        await session.execute(
            select(func.max(QueueItem.priority)).where(QueueItem.state.in_(OPEN_STATES))
        )
    ).scalar_one()
    item.priority = (max_priority or 0) + 1
    await PgEventPublisher(session)(
        QueueItemChanged(
            item_id=item.id, paper_id=item.paper_id, state=item.state, priority=item.priority
        )
    )
    return item


async def drop(session: AsyncSession, item_id: UUID, *, by: UUID | None = None) -> QueueItem:
    """Cancel a non-terminal item — **always**, including a ``running`` one.

    Semantic (for T8b): drop never fails with "item is running". The runner checks the item
    state at every step boundary and stops there, so a running item is cancelled and stops
    after its current step. Because the step transaction no longer holds the item row lock
    while a step executes, this call never blocks for a whole step — at most for a short
    transition transaction.
    """
    item = await _locked_item(session, item_id)
    if item.state.is_terminal:
        raise ValueError(f"cannot drop a {item.state.value} item")
    now = await _db_now(session)
    item.state = QueueItemState.CANCELLED
    item.finished_at = now
    item.current_step = None
    item.heartbeat_at = None
    await PgEventPublisher(session)(
        QueueItemChanged(
            item_id=item.id, paper_id=item.paper_id, state=item.state, priority=item.priority
        )
    )
    return item


async def retry(session: AsyncSession, item_id: UUID) -> QueueItem:
    """Re-enqueue a ``failed`` item at its original priority (PATCH with an empty body).

    The dispatcher only claims items of ``active`` runs, so a ``done`` run is reactivated
    (``refresh_run`` marks it done again once the item finishes) and an item of a ``cancelled``
    run is detached from it; a ``paused`` run keeps the item waiting until it is resumed.

    Raises ``ValueError`` (API 409) if the paper already has another non-terminal item —
    re-queueing the failed row would violate ``uq_queue_items_open_paper``.
    """
    item = await _locked_item(session, item_id)
    if item.state != QueueItemState.FAILED:
        raise ValueError(f"only failed items can be retried (state is {item.state.value})")
    open_conflict = (
        await session.execute(
            select(QueueItem.id).where(
                QueueItem.paper_id == item.paper_id,
                QueueItem.id != item.id,
                QueueItem.state.in_(OPEN_STATES),
            )
        )
    ).scalar_one_or_none()
    if open_conflict is not None:
        raise ValueError(
            f"paper {item.paper_id} already has an open item (queue item {open_conflict})"
        )
    try:
        item.state = QueueItemState.QUEUED
        item.attempts = 0
        item.last_error = None
        item.not_before = None
        item.finished_at = None
        item.started_at = None
        item.heartbeat_at = None
        item.current_step = None
        await session.flush()
    except IntegrityError as exc:
        # Lost a race with a concurrent enqueue of the same paper.
        raise ValueError(f"paper {item.paper_id} already has an open queue item") from exc
    if item.exploration_run_id is not None:
        run = await _locked_run(session, item.exploration_run_id)
        if run.state == ExplorationRunState.DONE:
            await _set_run_state(session, run, ExplorationRunState.ACTIVE)
        elif run.state == ExplorationRunState.CANCELLED:
            item.exploration_run_id = None
            await session.flush()
    await PgEventPublisher(session)(
        QueueItemChanged(
            item_id=item.id, paper_id=item.paper_id, state=item.state, priority=item.priority
        )
    )
    return item


# ---------------------------------------------------------------------------
# Exploration runs
# ---------------------------------------------------------------------------


async def _locked_run(session: AsyncSession, run_id: UUID) -> ExplorationRun:
    run = (
        await session.execute(
            select(ExplorationRun).where(ExplorationRun.id == run_id).with_for_update()
        )
    ).scalar_one_or_none()
    if run is None:
        raise LookupError(f"exploration run {run_id} not found")
    return run


async def _set_run_state(
    session: AsyncSession, run: ExplorationRun, state: ExplorationRunState
) -> ExplorationRun:
    run.state = state
    await PgEventPublisher(session)(
        ExplorationRunChanged(
            run_id=run.id,
            seed_paper_id=run.seed_paper_id,
            state=state,
            counts=run.counts,
        )
    )
    return run


async def pause_run(session: AsyncSession, run_id: UUID) -> ExplorationRun:
    """Pause an exploration run; its queued items are skipped while paused."""
    return await _set_run_state(
        session, await _locked_run(session, run_id), ExplorationRunState.PAUSED
    )


async def resume_run(session: AsyncSession, run_id: UUID) -> ExplorationRun:
    """Resume a paused exploration run."""
    return await _set_run_state(
        session, await _locked_run(session, run_id), ExplorationRunState.ACTIVE
    )


async def cancel_run(session: AsyncSession, run_id: UUID) -> ExplorationRun:
    """Cancel an exploration run and cancel its pending (queued/parked) items.

    The papers stay as unprocessed stubs and can be re-enqueued later (design §6.6). A running
    item of the run is left to finish its current step.
    """
    run = await _locked_run(session, run_id)
    if run.state == ExplorationRunState.CANCELLED:
        return run
    publisher = PgEventPublisher(session)
    items = (
        (
            await session.execute(
                select(QueueItem)
                .where(
                    QueueItem.exploration_run_id == run_id,
                    QueueItem.state.in_((QueueItemState.QUEUED, QueueItemState.PARKED)),
                )
                .with_for_update()
            )
        )
        .scalars()
        .all()
    )
    now = await _db_now(session)
    for item in items:
        item.state = QueueItemState.CANCELLED
        item.finished_at = now
        item.current_step = None
        item.heartbeat_at = None
        await publisher(
            QueueItemChanged(
                item_id=item.id, paper_id=item.paper_id, state=item.state, priority=item.priority
            )
        )
    return await _set_run_state(session, run, ExplorationRunState.CANCELLED)
