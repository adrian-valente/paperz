"""Delivery tests for the ``paperz_events`` NOTIFY channel (committed data + a real LISTEN
connection): item state changes, step changes, paper status changes and queue state changes are
delivered on commit — and not delivered on rollback."""

import asyncio

import asyncpg  # type: ignore[import-untyped]
import pytest
from sqlalchemy import select

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.events import (
    EVENTS_CHANNEL,
    Event,
    PaperStatusChanged,
    QueueItemChanged,
    QueueStateChanged,
    QueueStepChanged,
    decode_event,
)
from paperz.core.settings import Settings
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.queue import service
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db


class Listener:
    """An asyncpg LISTEN connection collecting decoded events (asyncpg dispatches notifications
    while the connection reads, so ``drain`` polls with a dummy query)."""

    def __init__(self, conn: "asyncpg.Connection") -> None:
        self.conn = conn
        self.events: list[Event] = []

    async def start(self) -> None:
        await self.conn.execute(f"LISTEN {EVENTS_CHANNEL}")
        await self.conn.add_listener(
            EVENTS_CHANNEL,
            lambda conn, pid, channel, payload: self.events.append(decode_event(payload)),
        )

    async def drain(self, seconds: float = 0.5) -> list[Event]:
        deadline = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < deadline:
            await self.conn.execute("SELECT 1")
            await asyncio.sleep(0.01)
        return self.events


async def make_listener(settings: Settings) -> Listener:
    dsn = settings.database_url.replace("postgresql+asyncpg", "postgresql")
    conn = await asyncpg.connect(dsn)
    listener = Listener(conn)
    await listener.start()
    return listener


async def test_claim_and_run_publish_the_full_event_sequence(
    committed_db: CommittedDB, settings: Settings
) -> None:
    paper = await committed_db.new_paper(**paper_kwargs("events"))
    sm = committed_db.sm
    listener = await make_listener(settings)
    try:
        async with sm() as session, session.begin():
            item_id = await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=100,
                depth=0,
                exploration_run_id=None,
                enqueued_by=None,
            )
        events = await listener.drain(0.3)
        assert [e.type for e in events] == ["queue.item"]
        first = events[0]
        assert isinstance(first, QueueItemChanged)
        assert first.item_id == item_id
        assert first.state is QueueItemState.QUEUED
        listener.events.clear()

        config = DispatcherConfig(
            poll_interval_s=0.05,
            heartbeat_interval_s=0.1,
            stale_heartbeat_s=30.0,
            recover_interval_s=3600.0,
        )
        dispatcher = Dispatcher(sm, Pipeline(fake_steps()), config)
        claimed = await dispatcher.claim_next()
        assert claimed == item_id
        await dispatcher.process_claimed(claimed)

        events = await listener.drain(0.5)
        types = [e.type for e in events]
        assert types.count("queue.item") == 2  # running, then done
        assert types.count("queue.step") == 5  # one per pipeline step
        assert types.count("paper.status") == 6  # 5 step statuses + ready
        running_events = [e for e in events if isinstance(e, QueueItemChanged)]
        assert running_events[0].state is QueueItemState.RUNNING
        assert running_events[-1].state is QueueItemState.DONE
        step_events = [e for e in events if isinstance(e, QueueStepChanged)]
        assert [e.step for e in step_events] == [
            "resolve",
            "pdf_search",
            "parse",
            "analyze",
            "explore",
        ]
        status_events = [e for e in events if isinstance(e, PaperStatusChanged)]
        assert status_events[-1].status is PaperStatus.READY
    finally:
        await listener.conn.close()


async def test_pause_publishes_queue_state_event(
    committed_db: CommittedDB, settings: Settings
) -> None:
    sm = committed_db.sm
    listener = await make_listener(settings)
    try:
        async with sm() as session, session.begin():
            await service.pause(session, reason="coffee break")
        events = await listener.drain(0.3)
        assert len(events) == 1
        event = events[0]
        assert isinstance(event, QueueStateChanged)
        assert event.paused is True
        assert event.concurrency == 1
        assert event.reason == "coffee break"
        async with sm() as session, session.begin():
            await service.resume(session)
        events = await listener.drain(0.3)
        last = events[-1]
        assert isinstance(last, QueueStateChanged)
        assert last.paused is False
    finally:
        await listener.conn.close()


async def test_rollback_publishes_nothing(committed_db: CommittedDB, settings: Settings) -> None:
    paper = await committed_db.new_paper(**paper_kwargs("events-rb"))
    sm = committed_db.sm
    listener = await make_listener(settings)
    try:
        async with sm() as session:
            await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=1,
                depth=1,
                exploration_run_id=None,
                enqueued_by=None,
            )
            await session.rollback()
        events = await listener.drain(0.3)
        assert events == []
        async with sm() as session:
            row = (
                await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
            ).scalar_one_or_none()
        assert row is None
    finally:
        await listener.conn.close()
