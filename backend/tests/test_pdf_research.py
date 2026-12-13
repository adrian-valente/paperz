"""the open-access PDF re-search service (``paperz.pipeline.pdf_research``; sprint 4).

Covers: the eligibility query (needs_pdf papers without a queued/running item, parked items
included, optional staleness filter and limit), the enqueue (parked item reactivated at the lowest
priority, starting at ``pdf_search`` with all steps, paper progress reset), idempotence, the
frozen-clock periodic run and the ``pdf.research`` settings reader. All on the per-worktree
Postgres inside a rolled-back transaction; the periodic run uses a savepoint-bound sessionmaker
(the ``db_sm`` pattern of ``test_reviews_support``), so nothing commits for real.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SettingKey,
)
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import PdfResearchSchedule
from paperz.core.settings import Settings
from paperz.models.ops import Setting
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline import pdf_research
from paperz.pipeline.pdf_research import (
    PDF_RESEARCH_MAX_PER_RUN,
    PDF_RESEARCH_PRIORITY,
    SKIP_ALREADY_QUEUED,
    SKIP_NOT_NEEDS_PDF,
)
from tests.test_api_analysis_support import make_paper
from tests.test_reviews_support import make_user

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


@pytest.fixture
async def user_id(db_session: AsyncSession) -> UUID:
    return await make_user(db_session)


async def _needs_pdf_paper(
    db: AsyncSession,
    title: str,
    *,
    searched_at: datetime | None = None,
    item_state: QueueItemState | None = QueueItemState.PARKED,
    priority: int = 40,
) -> Paper:
    paper = await make_paper(
        db,
        title=title,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        pdf_searched_at=searched_at,
    )
    if item_state is not None:
        db.add(
            QueueItem(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=priority,
                state=item_state,
            )
        )
    await db.flush()
    return paper


async def _item(db: AsyncSession, paper_id: UUID) -> QueueItem:
    return (await db.execute(select(QueueItem).where(QueueItem.paper_id == paper_id))).scalar_one()


async def test_t48_needs_pdf_papers_skips_queued_and_running(db_session: AsyncSession) -> None:
    parked = await _needs_pdf_paper(db_session, "parked", item_state=QueueItemState.PARKED)
    queued = await _needs_pdf_paper(db_session, "queued", item_state=QueueItemState.QUEUED)
    running = await _needs_pdf_paper(db_session, "running", item_state=QueueItemState.RUNNING)
    no_item = await _needs_pdf_paper(db_session, "no-item", item_state=None)
    ready = await make_paper(
        db_session, "ready", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND
    )
    found = {p.id for p in await pdf_research.needs_pdf_papers(db_session)}
    assert found == {parked.id, no_item.id}
    assert queued.id not in found and running.id not in found and ready.id not in found


async def test_needs_pdf_papers_leaves_references_out(db_session: AsyncSession) -> None:
    library = await _needs_pdf_paper(db_session, "library", item_state=None)
    reference = await make_paper(
        db_session,
        "reference",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        in_library=False,
    )
    found = {p.id for p in await pdf_research.needs_pdf_papers(db_session)}
    assert library.id in found
    assert reference.id not in found


async def test_t48_needs_pdf_papers_staleness_and_limit(db_session: AsyncSession) -> None:
    await _needs_pdf_paper(db_session, "old", searched_at=NOW - timedelta(days=40))
    await _needs_pdf_paper(db_session, "recent", searched_at=NOW - timedelta(days=10))
    await _needs_pdf_paper(db_session, "never", searched_at=None)
    stale_before = NOW - timedelta(days=30)
    found = await pdf_research.needs_pdf_papers(db_session, stale_before=stale_before)
    assert {p.title for p in found} == {"old", "never"}
    # Never-searched first, then oldest search first.
    assert [p.title for p in found] == ["never", "old"]
    limited = await pdf_research.needs_pdf_papers(db_session, stale_before=stale_before, limit=1)
    assert [p.title for p in limited] == ["never"]


async def test_t48_enqueue_reactivates_the_parked_item_at_the_lowest_priority(
    db_session: AsyncSession,
) -> None:
    paper = await _needs_pdf_paper(db_session, "parked", priority=40)
    await db_session.execute(
        update(Paper).where(Paper.id == paper.id).values(last_completed_step=StepName.PDF_SEARCH)
    )
    await db_session.flush()
    item_id = await pdf_research.enqueue_pdf_research(
        db_session, paper, enqueued_by=await make_user(db_session)
    )
    item = await _item(db_session, paper.id)
    assert item.id == item_id
    assert item.state == QueueItemState.QUEUED  # parked -> reactivated
    assert item.kind == QueueItemKind.REPROCESS
    assert item.priority == PDF_RESEARCH_PRIORITY  # demoted below every user item (was 40)
    assert item.start_step == StepName.PDF_SEARCH
    assert item.steps is None  # all steps from pdf_search on: a found PDF continues through analyze
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.last_completed_step is None  # so the runner re-runs pdf_search


async def test_t48_enqueue_inserts_a_fresh_item_when_none_is_open(db_session: AsyncSession) -> None:
    paper = await _needs_pdf_paper(db_session, "no-item", item_state=None)
    item_id = await pdf_research.enqueue_pdf_research(db_session, paper, enqueued_by=None)
    item = await _item(db_session, paper.id)
    assert item.id == item_id
    assert item.state == QueueItemState.QUEUED
    assert item.priority == PDF_RESEARCH_PRIORITY
    assert item.start_step == StepName.PDF_SEARCH
    assert item.steps is None
    assert item.enqueued_by is None  # the system (periodic run) enqueues with NULL


async def test_t48_research_one_paper(db_session: AsyncSession, user_id: UUID) -> None:
    paper, skipped = await pdf_research.research_one_paper(db_session, uuid4(), enqueued_by=user_id)
    assert paper is None and skipped == "paper not found"

    ready = await make_paper(
        db_session, "ready", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND
    )
    paper, skipped = await pdf_research.research_one_paper(
        db_session, ready.id, enqueued_by=user_id
    )
    assert skipped == SKIP_NOT_NEEDS_PDF

    parked = await _needs_pdf_paper(db_session, "parked")
    paper, skipped = await pdf_research.research_one_paper(
        db_session, parked.id, enqueued_by=user_id
    )
    assert skipped is None and paper is not None and paper.id == parked.id
    assert (await _item(db_session, parked.id)).state == QueueItemState.QUEUED

    # Idempotent: asking again while the re-search is queued reports the skip, no second item.
    paper, skipped = await pdf_research.research_one_paper(
        db_session, parked.id, enqueued_by=user_id
    )
    assert skipped == SKIP_ALREADY_QUEUED
    items = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == parked.id)))
        .scalars()
        .all()
    )
    assert len(items) == 1

    # A running item is skipped too.
    running = await _needs_pdf_paper(db_session, "running", item_state=QueueItemState.RUNNING)
    _paper, skipped = await pdf_research.research_one_paper(
        db_session, running.id, enqueued_by=user_id
    )
    assert skipped == SKIP_ALREADY_QUEUED


async def test_t48_enqueue_needs_pdf_research_counts(db_session: AsyncSession) -> None:
    await _needs_pdf_paper(db_session, "a")
    await _needs_pdf_paper(db_session, "b")
    await _needs_pdf_paper(db_session, "queued", item_state=QueueItemState.QUEUED)
    eligible, enqueued = await pdf_research.enqueue_needs_pdf_research(db_session, enqueued_by=None)
    assert (eligible, enqueued) == (2, 2)


async def test_t48_research_due_papers_frozen_clock(db_session: AsyncSession) -> None:
    old = await _needs_pdf_paper(db_session, "old", searched_at=NOW - timedelta(days=40))
    recent = await _needs_pdf_paper(db_session, "recent", searched_at=NOW - timedelta(days=10))
    never = await _needs_pdf_paper(db_session, "never", searched_at=None)
    enqueued = await pdf_research.research_due_papers(
        db_session, now=NOW, interval_days=30, enqueued_by=None
    )
    assert enqueued == 2
    assert (await _item(db_session, old.id)).state == QueueItemState.QUEUED
    assert (await _item(db_session, never.id)).state == QueueItemState.QUEUED
    # The recently searched paper is not due.
    assert (await _item(db_session, recent.id)).state == QueueItemState.PARKED
    # A per-run cap applies (never-searched first).
    old_id, never_id = old.id, never.id
    await db_session.execute(
        update(QueueItem)
        .where(QueueItem.paper_id.in_([old_id, never_id]))
        .values(state=QueueItemState.PARKED)
    )
    await db_session.flush()
    enqueued = await pdf_research.research_due_papers(
        db_session, now=NOW, interval_days=30, limit=1, enqueued_by=None
    )
    assert enqueued == 1
    assert (await _item(db_session, never_id)).state == QueueItemState.QUEUED
    assert (await _item(db_session, old_id)).state == QueueItemState.PARKED


async def test_t48_pdf_research_schedule_reader(db_session: AsyncSession) -> None:
    # The migration seeds the row (off by default).
    schedule = await pdf_research.pdf_research_schedule(db_session)
    assert schedule == PdfResearchSchedule()
    assert schedule.enabled is False and schedule.interval_days == 30
    # A user's own value is parsed.
    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.PDF_RESEARCH)
        .values(value={"enabled": True, "interval_days": 7})
    )
    await db_session.flush()
    schedule = await pdf_research.pdf_research_schedule(db_session)
    assert schedule.enabled is True and schedule.interval_days == 7
    # A malformed value falls back to off.
    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.PDF_RESEARCH)
        .values(value={"enabled": True, "interval_days": 0})
    )
    await db_session.flush()
    assert await pdf_research.pdf_research_schedule(db_session) == PdfResearchSchedule()
    # A missing row (a pre-0017 database) is off too.
    await db_session.execute(delete(Setting).where(Setting.key == SettingKey.PDF_RESEARCH))
    await db_session.flush()
    assert await pdf_research.pdf_research_schedule(db_session) == PdfResearchSchedule()


@pytest.fixture
async def db_sm(db_session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    assert db_session.bind is not None
    return async_sessionmaker(
        bind=db_session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


async def test_t48_periodic_run_disabled_by_default(
    db_session: AsyncSession, db_sm: async_sessionmaker[AsyncSession]
) -> None:
    await _needs_pdf_paper(db_session, "never", searched_at=None)
    enqueued = await pdf_research.run_periodic_pdf_research(db_sm, now=NOW)
    assert enqueued == 0
    paper = (await db_session.execute(select(Paper))).scalars().one()
    assert (await _item(db_session, paper.id)).state == QueueItemState.PARKED


async def test_t48_periodic_run_enqueues_only_due_papers(
    db_session: AsyncSession, db_sm: async_sessionmaker[AsyncSession]
) -> None:
    old = await _needs_pdf_paper(db_session, "old", searched_at=NOW - timedelta(days=90))
    recent = await _needs_pdf_paper(db_session, "recent", searched_at=NOW - timedelta(days=2))
    never = await _needs_pdf_paper(db_session, "never", searched_at=None)
    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.PDF_RESEARCH)
        .values(value={"enabled": True, "interval_days": 30})
    )
    await db_session.flush()
    enqueued = await pdf_research.run_periodic_pdf_research(db_sm, now=NOW)
    assert enqueued == 2
    assert (await _item(db_session, old.id)).state == QueueItemState.QUEUED
    assert (await _item(db_session, never.id)).state == QueueItemState.QUEUED
    assert (await _item(db_session, recent.id)).state == QueueItemState.PARKED
    assert PDF_RESEARCH_MAX_PER_RUN == 20


async def test_t48_worker_registers_the_periodic_pdf_research_task(
    db_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    """The worker registers ``pdf-research`` on the maintenance lane as a periodic task (daily
    cron), like ``evict-expired-cache`` — but it does nothing while the schedule is off."""
    from procrastinate import App
    from procrastinate.testing import InMemoryConnector

    from paperz.contracts.fakes import FakeLlmClient, InMemoryPromptRepo
    from paperz.llm.defaults.reviews import REVIEW_TEMPLATES
    from paperz.worker import PDF_RESEARCH_CRON, PDF_RESEARCH_TASK, register_maintenance_tasks

    app = App(connector=InMemoryConnector())
    register_maintenance_tasks(
        app,
        db_sm,
        settings=settings,
        llm=FakeLlmClient(),
        prompts=InMemoryPromptRepo(list(REVIEW_TEMPLATES)),
    )
    assert PDF_RESEARCH_TASK in app.tasks
    periodic = app.periodic_registry.periodic_tasks
    assert (PDF_RESEARCH_TASK, "") in periodic
    assert periodic[(PDF_RESEARCH_TASK, "")].cron == PDF_RESEARCH_CRON
