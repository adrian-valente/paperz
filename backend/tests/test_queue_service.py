"""Tests for the queue service (``paperz.queue.service``) used by the API routes:
``get_overview`` (running item, counts, next items with positions, ETA, paused sources),
``pause``/``resume``, ``bump``, ``drop`` and ``retry``."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    PaperStatus,
    QueueItemState,
)
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Author, PaperAuthor
from paperz.models.queue import StepTiming
from paperz.queue import service
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import make_item, make_paper

pytestmark = pytest.mark.db


async def test_get_overview_empty_queue(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        overview = await service.get_overview(session)
    assert overview.paused is False
    assert overview.concurrency == 1
    assert overview.running is None
    assert overview.counts.by_state == {}
    assert overview.next_items == []
    assert overview.eta_seconds == 0.0
    assert overview.paused_sources == []


async def test_get_overview_shapes_running_counts_next_and_positions(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        running_paper = await make_paper(session, title="running", status=PaperStatus.PDF_SEARCH)
        q1 = await make_paper(session, title="q1")
        author = Author(name="Alice")
        session.add(author)
        await session.flush()
        session.add(PaperAuthor(paper_id=q1.id, author_id=author.id, position=0))
        q2 = await make_paper(session, title="q2")
        q3 = await make_paper(session, title="q3")
        parked_p = await make_paper(session, title="parked", status=PaperStatus.NEEDS_PDF)
        failed_p = await make_paper(session, title="failed", status=PaperStatus.FAILED)
        done_p = await make_paper(session, title="done", status=PaperStatus.READY)
        running = await make_item(
            session,
            running_paper,
            state=QueueItemState.RUNNING,
            priority=40,
            current_step=StepName.PDF_SEARCH,
            heartbeat_at=datetime.now(UTC),
        )
        await make_item(
            session,
            q1,
            priority=40,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        await make_item(
            session,
            q2,
            priority=30,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 2, tzinfo=UTC),
        )
        await make_item(
            session,
            q3,
            priority=40,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC),
        )
        await make_item(session, parked_p, state=QueueItemState.PARKED, priority=40)
        await make_item(
            session,
            failed_p,
            state=QueueItemState.FAILED,
            priority=40,
            last_error="boom",
            attempts=3,
        )
        await make_item(session, done_p, state=QueueItemState.DONE, priority=40)
        overview = await service.get_overview(session)

    assert overview.paused is False
    assert overview.running is not None
    assert overview.running.id == running.id
    assert overview.running.state is QueueItemState.RUNNING
    assert overview.running.current_step == "pdf_search"
    assert overview.running.paper.title == "running"
    assert overview.running.position is None
    # by_state counts items in every state
    assert overview.counts.by_state == {
        QueueItemState.RUNNING: 1,
        QueueItemState.QUEUED: 3,
        QueueItemState.PARKED: 1,
        QueueItemState.FAILED: 1,
        QueueItemState.DONE: 1,
    }
    # next items: claimable queued in claim order with 1-based positions, then parked, then
    # failed (the queue view shows those in the same table for resume/retry) — with no
    # position.
    assert [i.paper.title for i in overview.next_items] == [
        "q1",
        "q3",
        "q2",
        "parked",
        "failed",
    ]
    assert [i.position for i in overview.next_items] == [1, 2, 3, None, None]
    assert [i.state for i in overview.next_items] == [
        QueueItemState.QUEUED,
        QueueItemState.QUEUED,
        QueueItemState.QUEUED,
        QueueItemState.PARKED,
        QueueItemState.FAILED,
    ]
    assert overview.next_items[0].paper.authors[0].name == "Alice"
    assert overview.next_items[-1].last_error == "boom"


async def test_eta_single_group_uses_that_groups_median(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """All timed papers ended in needs_pdf: the ETA uses that group's median alone."""
    async with db_sm() as session, session.begin():
        hist = await make_paper(session, title="h", status=PaperStatus.NEEDS_PDF)
        session.add(StepTiming(paper_id=hist.id, step=StepName.RESOLVE, duration_ms=4000))
        q = await make_paper(session, title="q")
        await make_item(session, q)
        eta = await service.compute_eta_seconds(session)
    assert eta == pytest.approx(4.0)
