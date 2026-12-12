"""Tests for the Postgres ``Enqueuer`` (``paperz.queue.enqueue.PgEnqueuer``).

Covers the contract: one non-terminal item per paper, update-instead-of-duplicate with max
priority, reactivation of a PARKED item (``resume_after_pdf``), race safety of
concurrent enqueues, the ``last_completed_step`` reset on fresh inserts, the ``queue.item`` event
on commit (rollback: ``test_queue_events.py``).
"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import QueueItemKind, QueueItemState
from paperz.contracts.events import EVENTS_CHANNEL, decode_event
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.models.queue import QueueItem
from paperz.queue.enqueue import PgEnqueuer
from tests.test_queue_support import (
    CommittedDB,
    get_item,
    get_paper,
    make_paper,
    paper_kwargs,
)
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_queue_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db


async def enqueue(
    sm: async_sessionmaker[AsyncSession],
    paper_id: UUID,
    *,
    kind: QueueItemKind = QueueItemKind.PROCESS,
    priority: int = 10,
    start_step: StepName | None = None,
    steps: list[StepName] | None = None,
) -> UUID:
    async with sm() as session, session.begin():
        return await PgEnqueuer(session)(
            paper_id=paper_id,
            kind=kind,
            priority=priority,
            enqueued_by=None,
            start_step=start_step,
            steps=steps,
        )


async def test_enqueue_inserts_a_new_queued_item(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item_id = await enqueue(db_sm, paper.id, priority=100, steps=[StepName.PARSE])
        item = await get_item(session, item_id)
        assert item.paper_id == paper.id
        assert item.state is QueueItemState.QUEUED
        assert item.priority == 100
        assert item.kind is QueueItemKind.PROCESS
        assert item.attempts == 0
        assert item.steps == [StepName.PARSE]
        assert item.start_step is None


async def test_enqueue_twice_updates_max_priority_same_id(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
    first = await enqueue(db_sm, paper.id, priority=40)
    second = await enqueue(db_sm, paper.id, priority=100)
    assert first == second
    async with db_sm() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(QueueItem).where(QueueItem.paper_id == paper.id)
            )
        ).scalar_one()
        assert count == 1
        item = await get_item(session, first)
        assert item.priority == 100
        assert item.state is QueueItemState.QUEUED


async def test_enqueue_lower_priority_keeps_higher(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
    item_id = await enqueue(db_sm, paper.id, priority=100)
    await enqueue(db_sm, paper.id, priority=30)
    async with db_sm() as session:
        item = await get_item(session, item_id)
        assert item.priority == 100


async def test_enqueue_reactivates_a_parked_item(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """``resume_after_pdf`` for a parked paper reuses the parked row (kind, start_step, queued,
    priority=max) instead of inserting a duplicate."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
    parked_id = await enqueue(db_sm, paper.id, priority=40)
    async with db_sm() as session, session.begin():
        item = await get_item(session, parked_id)
        item.state = QueueItemState.PARKED
        item.attempts = 2
        item.last_error = "boom"
        item.not_before = datetime.now(UTC) + timedelta(hours=1)
        item.current_step = StepName.PDF_SEARCH
        item.finished_at = datetime.now(UTC)
    reactivated = await enqueue(
        db_sm,
        paper.id,
        kind=QueueItemKind.RESUME_AFTER_PDF,
        priority=90,
        start_step=StepName.PARSE,
    )
    assert reactivated == parked_id
    async with db_sm() as session:
        item = await get_item(session, parked_id)
        assert item.state is QueueItemState.QUEUED
        assert item.kind is QueueItemKind.RESUME_AFTER_PDF
        assert item.start_step is StepName.PARSE
        assert item.priority == 90
        assert item.attempts == 0
        assert item.last_error is None
        assert item.not_before is None
        assert item.current_step is None
        assert item.finished_at is None


async def test_enqueue_running_item_bumps_priority_but_keeps_running(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
    item_id = await enqueue(db_sm, paper.id, priority=10)
    async with db_sm() as session, session.begin():
        item = await get_item(session, item_id)
        item.state = QueueItemState.RUNNING
        item.current_step = StepName.RESOLVE
    await enqueue(db_sm, paper.id, priority=100)
    async with db_sm() as session:
        item = await get_item(session, item_id)
        assert item.state is QueueItemState.RUNNING
        assert item.priority == 100
        assert item.current_step is StepName.RESOLVE


async def test_fresh_insert_resets_last_completed_step_but_conflict_does_not(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session, last_completed_step=StepName.REFERENCES)
        paper_id = paper.id
    item_id = await enqueue(db_sm, paper_id)
    async with db_sm() as session, session.begin():
        assert (await get_paper(session, paper_id)).last_completed_step is None
        paper = await get_paper(session, paper_id)
        paper.last_completed_step = StepName.PDF_SEARCH
    await enqueue(db_sm, paper_id, priority=99)
    async with db_sm() as session:
        assert (await get_paper(session, paper_id)).last_completed_step is StepName.PDF_SEARCH
        assert (await get_item(session, item_id)).priority == 99


async def test_concurrent_enqueues_create_a_single_item(committed_db: CommittedDB) -> None:
    """Two connections enqueue the same paper at once: ``INSERT ... ON CONFLICT`` serializes
    them and exactly one row exists, with the max priority."""
    paper = await committed_db.new_paper(title="race", doi="10.5555/race-1")
    sm = committed_db.sm

    async def one(priority: int) -> UUID:
        async with sm() as session, session.begin():
            return await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=priority,
                enqueued_by=None,
            )

    id_a, id_b = await asyncio.gather(one(100), one(40))
    assert id_a == id_b
    async with sm() as session:
        count = (
            await session.execute(
                select(func.count()).select_from(QueueItem).where(QueueItem.paper_id == paper.id)
            )
        ).scalar_one()
        assert count == 1
        item = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
        ).scalar_one()
        assert item.priority == 100
        assert item.state is QueueItemState.QUEUED


async def test_enqueue_publishes_item_event_on_commit(
    committed_db: CommittedDB, settings: Settings
) -> None:
    """The enqueue's ``queue.item`` NOTIFY is delivered when the caller's transaction commits."""
    paper = await committed_db.new_paper(title="evt", doi="10.5555/evt-1")
    dsn = settings.database_url.replace("postgresql+asyncpg", "postgresql")
    listener = await asyncpg.connect(dsn)
    await listener.execute(f"LISTEN {EVENTS_CHANNEL}")
    received: list[str] = []
    await listener.add_listener(
        EVENTS_CHANNEL, lambda conn, pid, channel, payload: received.append(payload)
    )
    try:
        item_id = await enqueue(committed_db.sm, paper.id, priority=100)
        for _ in range(200):
            if received:
                break
            # asyncpg dispatches notifications while the connection reads
            await listener.execute("SELECT 1")
            await asyncio.sleep(0.01)
        assert len(received) == 1
        from paperz.contracts.events import QueueItemChanged

        event = decode_event(received[0])
        assert isinstance(event, QueueItemChanged)
        assert event.type == "queue.item"
        assert event.item_id == item_id
        assert event.state is QueueItemState.QUEUED
        assert event.priority == 100
    finally:
        await listener.close()


async def test_bulk_enqueue_in_one_transaction_keeps_fifo_order(
    committed_db: CommittedDB,
) -> None:
    """Bulk enqueues in one step transaction; ``clock_timestamp()`` keeps their FIFO order
    (``now()`` would be identical for all of them)."""
    papers = [await committed_db.new_paper(**paper_kwargs(f"bulk-{i}")) for i in range(5)]
    sm = committed_db.sm
    ids: list[UUID] = []
    async with sm() as session, session.begin():
        for paper in papers:
            ids.append(
                await PgEnqueuer(session)(
                    paper_id=paper.id,
                    kind=QueueItemKind.PROCESS,
                    priority=40,
                    enqueued_by=None,
                )
            )
    assert len(set(ids)) == 5
    async with sm() as session:
        rows = (
            await session.execute(
                select(QueueItem.enqueued_at, QueueItem.paper_id)
                .where(QueueItem.paper_id.in_([p.id for p in papers]))
                .order_by(QueueItem.enqueued_at)
            )
        ).all()
    assert [row.paper_id for row in rows] == [p.id for p in papers]
