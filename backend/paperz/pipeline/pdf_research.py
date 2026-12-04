"""Manual (and optional periodic) re-search of open-access PDFs for ``needs_pdf`` papers (sprint 4
T48; planning/2026-12-04-sprint-4.md, design §6.3/§6.7).

A ``needs_pdf`` paper's queue item is **parked** when the ``pdf_search`` step finds no PDF. This
module re-queues that search work: :func:`enqueue_pdf_research` reactivates the parked item (or
inserts a fresh one) at :data:`PDF_RESEARCH_PRIORITY` — **below every user item** — starting at
``pdf_search`` with all steps enabled, so a found PDF continues through parse and analyze like any
found PDF (that is the cost the user accepts by clicking "search again"). The search itself always
runs in the worker through the normal queue, one paper at a time (the dispatcher's concurrency),
never in the API request. Enqueueing is **idempotent**: papers that already have a queued/running
item are skipped.

``papers.pdf_searched_at`` (migration 0017) records when the ``pdf_search`` step last ran a search
(NULL = before the column existed); the Needs-PDF page shows it and the periodic task uses it.

The periodic re-search is **off by default** and configured by ``settings['pdf.research']``
(:class:`~paperz.contracts.sources.PdfResearchSchedule`): when enabled, the worker's Procrastinate
task (registered in :mod:`paperz.worker`) re-searches ``needs_pdf`` papers whose last search is
older than ``interval_days`` (or never ran), at most :data:`PDF_RESEARCH_MAX_PER_RUN` per run.
"""

import logging
from datetime import datetime, timedelta
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState, SettingKey
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import PdfResearchSchedule
from paperz.models.ops import Setting
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.queue.enqueue import PgEnqueuer

__all__ = [
    "PDF_RESEARCH_MAX_PER_RUN",
    "PDF_RESEARCH_PRIORITY",
    "PDF_RESEARCH_TASK",
    "SKIP_ALREADY_QUEUED",
    "SKIP_NOT_NEEDS_PDF",
    "enqueue_needs_pdf_research",
    "enqueue_pdf_research",
    "needs_pdf_papers",
    "pdf_research_schedule",
    "research_due_papers",
    "research_one_paper",
    "run_periodic_pdf_research",
]

logger = logging.getLogger("paperz.pipeline.pdf_research")

#: Queue priority of a PDF re-search item: below every user item (``USER_ADDED`` 100,
#: ``RESUME_AFTER_PDF`` 90, ``MANUAL_REPROCESS`` 80, ``IMPORT`` 50) and below exploration items
#: (40/30), so re-searches run behind all user work. The frozen
#: :class:`~paperz.contracts.pipeline.Priority` class cannot grow a member, so the constant lives
#: here.
PDF_RESEARCH_PRIORITY = 20

#: Procrastinate task name of the periodic re-search (registered on the maintenance lane in
#: :mod:`paperz.worker`).
PDF_RESEARCH_TASK = "pdf-research"

#: How many papers one periodic run re-searches at most (the manual "search all again" has no
#: limit).
PDF_RESEARCH_MAX_PER_RUN = 20

#: Skip reasons of :func:`research_one_paper` (the API maps them to its status codes).
SKIP_NOT_NEEDS_PDF = "paper is not waiting for a PDF"
SKIP_ALREADY_QUEUED = "paper already has a queued or running item"


async def pdf_research_schedule(session: AsyncSession) -> PdfResearchSchedule:
    """The ``settings['pdf.research']`` row parsed as :class:`PdfResearchSchedule`; **off by
    default** when the row is missing or malformed (the seed of migration 0017 is off)."""
    value = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.PDF_RESEARCH))
    ).scalar_one_or_none()
    if value is None:
        return PdfResearchSchedule()
    try:
        return PdfResearchSchedule.model_validate(value)
    except ValidationError:
        logger.warning("pdf.research setting is not a valid PdfResearchSchedule: %r", value)
        return PdfResearchSchedule()


def _queued_or_running_exists() -> ColumnElement[bool]:
    """Whether the outer ``papers`` row already has a queued/running item (parked items do not
    count — the enqueuer reactivates those)."""
    return (
        select(1)
        .select_from(QueueItem)
        .where(
            QueueItem.paper_id == Paper.id,
            QueueItem.state.in_((QueueItemState.QUEUED, QueueItemState.RUNNING)),
        )
        .exists()
    )


async def needs_pdf_papers(
    session: AsyncSession,
    *,
    stale_before: datetime | None = None,
    limit: int | None = None,
) -> list[Paper]:
    """The ``needs_pdf`` papers eligible for a re-search: no queued/running item, and — when
    ``stale_before`` is given — last searched before it (``pdf_searched_at`` NULL counts as
    stale). Oldest search first (never-searched first), then creation order."""
    stmt = select(Paper).where(Paper.status == PaperStatus.NEEDS_PDF, ~_queued_or_running_exists())
    if stale_before is not None:
        stmt = stmt.where(
            or_(Paper.pdf_searched_at.is_(None), Paper.pdf_searched_at < stale_before)
        )
    stmt = stmt.order_by(Paper.pdf_searched_at.asc().nulls_first(), Paper.created_at, Paper.id)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def enqueue_pdf_research(
    session: AsyncSession, paper: Paper, *, enqueued_by: UUID | None
) -> UUID:
    """Re-queue the paper's ``pdf_search`` work; returns the queue item id.

    The item starts at ``pdf_search`` with **all** steps enabled (a found PDF continues through
    parse and analyze), at :data:`PDF_RESEARCH_PRIORITY` — the enqueuer's ``ON CONFLICT`` keeps an
    existing ``steps`` value via ``COALESCE`` and never demotes the priority, so both are set
    authoritatively on the returned row in the same transaction. A reactivated parked item keeps
    the paper's ``last_completed_step`` (``pdf_search``, set when it parked), which would make the
    runner skip the search — so the paper's progress is reset and the item restarts at
    ``pdf_search``. Runs in the caller's transaction."""
    item_id = await PgEnqueuer(session)(
        paper_id=paper.id,
        kind=QueueItemKind.REPROCESS,
        priority=PDF_RESEARCH_PRIORITY,
        depth=paper.min_depth,
        exploration_run_id=None,
        enqueued_by=enqueued_by,
        start_step=StepName.PDF_SEARCH,
    )
    await session.execute(
        text("UPDATE queue_items SET steps = NULL, priority = :priority WHERE id = :id"),
        {"priority": PDF_RESEARCH_PRIORITY, "id": item_id},
    )
    await session.execute(
        text("UPDATE papers SET last_completed_step = NULL WHERE id = :paper_id"),
        {"paper_id": paper.id},
    )
    return item_id


async def research_one_paper(
    session: AsyncSession, paper_id: UUID, *, enqueued_by: UUID | None
) -> tuple[Paper | None, str | None]:
    """Re-search one paper. Returns ``(paper, skip_reason)``: ``paper`` is ``None`` when the id is
    unknown; ``skip_reason`` is ``None`` when the re-search was enqueued, else why it was skipped
    (the paper is not ``needs_pdf``, or already has a queued/running item — idempotent)."""
    paper = await session.get(Paper, paper_id)
    if paper is None:
        return None, "paper not found"
    if paper.status != PaperStatus.NEEDS_PDF:
        return paper, SKIP_NOT_NEEDS_PDF
    has_open = (
        await session.execute(
            select(QueueItem.id).where(
                QueueItem.paper_id == paper.id,
                QueueItem.state.in_((QueueItemState.QUEUED, QueueItemState.RUNNING)),
            )
        )
    ).first()
    if has_open is not None:
        return paper, SKIP_ALREADY_QUEUED
    await enqueue_pdf_research(session, paper, enqueued_by=enqueued_by)
    return paper, None


async def enqueue_needs_pdf_research(
    session: AsyncSession,
    *,
    enqueued_by: UUID | None,
    stale_before: datetime | None = None,
    limit: int | None = None,
) -> tuple[int, int]:
    """Re-search all eligible ``needs_pdf`` papers (see :func:`needs_pdf_papers`). Returns
    ``(eligible, enqueued)`` — equal unless a concurrent enqueue raced us."""
    papers = await needs_pdf_papers(session, stale_before=stale_before, limit=limit)
    for paper in papers:
        await enqueue_pdf_research(session, paper, enqueued_by=enqueued_by)
    return len(papers), len(papers)


async def research_due_papers(
    session: AsyncSession,
    *,
    now: datetime,
    interval_days: int,
    limit: int = PDF_RESEARCH_MAX_PER_RUN,
    enqueued_by: UUID | None = None,
) -> int:
    """Re-search the ``needs_pdf`` papers whose last PDF search is older than ``interval_days``
    (or never ran), at most ``limit`` of them (oldest first). ``now`` is injectable so tests run on
    a frozen clock. Returns how many were enqueued."""
    _eligible, enqueued = await enqueue_needs_pdf_research(
        session,
        enqueued_by=enqueued_by,
        stale_before=now - timedelta(days=interval_days),
        limit=limit,
    )
    return enqueued


async def run_periodic_pdf_research(
    sessionmaker: async_sessionmaker[AsyncSession], *, now: datetime
) -> int:
    """One periodic run (the worker's Procrastinate task body): read ``settings['pdf.research']``
    and, when enabled, re-search the due papers in one committed transaction. Returns how many
    were enqueued (0 when the schedule is off)."""
    async with sessionmaker() as session:
        schedule = await pdf_research_schedule(session)
        if not schedule.enabled:
            return 0
        enqueued = await research_due_papers(session, now=now, interval_days=schedule.interval_days)
        await session.commit()
        logger.info(
            "periodic pdf research (interval %d days): enqueued %d needs_pdf papers",
            schedule.interval_days,
            enqueued,
        )
        return enqueued
