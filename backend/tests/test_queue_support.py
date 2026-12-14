"""Shared helpers and fixtures for the queue tests.

Imported by the ``test_queue_*.py`` modules (fixtures are picked up when imported into a test
module's namespace).

Two database setups are used:

- ``db_sm``: a sessionmaker bound to **one connection inside a rolled-back outer transaction**
  (same idea as the ``db_session`` fixture in ``conftest.py``), for tests where the runner /
  dispatcher open their own sessions and transactions. Note: NOTIFY is only delivered on real
  commits, so event *delivery* is tested with committed data (see ``test_queue_events.py``).
- ``committed_sm``: a sessionmaker on a real engine with real commits, for multi-process and
  LISTEN/NOTIFY tests. Rows created through it are tracked and deleted again by the fixture, so
  tests never leave data behind.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem, StepTiming
from paperz.queue.dispatcher import DispatcherConfig

# Dispatcher config for in-process tests: heartbeat effectively disabled (the db_sm fixture
# shares one connection, which cannot run the heartbeat task concurrently with a step).
TEST_POLL = DispatcherConfig(
    poll_interval_s=0.05,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


@pytest.fixture
async def db_sm(settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessionmaker on one connection in an outer transaction rolled back after the test."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        sm = async_sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        try:
            yield sm
        finally:
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
async def committed_db(settings: Settings) -> AsyncIterator["CommittedDB"]:
    """Real engine with real commits, for multi-process and LISTEN/NOTIFY tests.

    Every paper created through :meth:`CommittedDB.new_paper` (and every label created
    through :meth:`CommittedDB.new_label`) is registered and deleted again after the test,
    so committed tests never leave data behind.
    """
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    db = CommittedDB(sm=sm)
    try:
        yield db
    finally:
        async with sm() as session, session.begin():
            # step_timings.paper_id is ON DELETE SET NULL: delete the rows explicitly, otherwise
            # NULL-paper timings leak into later tests that scan the table.
            await session.execute(delete(StepTiming).where(StepTiming.paper_id.in_(db.paper_ids)))
            await session.execute(delete(QueueItem).where(QueueItem.paper_id.in_(db.paper_ids)))
            await session.execute(delete(Paper).where(Paper.id.in_(db.paper_ids)))
            await session.execute(delete(PaperLabel).where(PaperLabel.label_id.in_(db.label_ids)))
            await session.execute(delete(Label).where(Label.id.in_(db.label_ids)))
            # restore the singleton so committed tests cannot leak state into others
            await session.execute(
                text(
                    "UPDATE queue_state SET paused = false, concurrency = 1, "
                    "paused_reason = NULL WHERE id = true"
                )
            )
        await engine.dispose()


class CommittedDB:
    """A sessionmaker plus a registry of the papers a test created (for cleanup)."""

    def __init__(self, *, sm: async_sessionmaker[AsyncSession]) -> None:
        self.sm = sm
        self.paper_ids: list[UUID] = []
        self.label_ids: list[UUID] = []

    async def new_paper(self, **kwargs: object) -> Paper:
        """Insert a committed paper (tracked for cleanup) and return it."""
        async with self.sm() as session, session.begin():
            paper = Paper(**kwargs)
            session.add(paper)
            await session.flush()
            self.paper_ids.append(paper.id)
            return paper

    async def new_label(self, **kwargs: object) -> Label:
        """Insert a committed label (tracked for cleanup) and return it."""
        async with self.sm() as session, session.begin():
            label = Label(**kwargs)
            session.add(label)
            await session.flush()
            self.label_ids.append(label.id)
            return label


async def make_paper(session: AsyncSession, title: str = "A paper", **kwargs: object) -> Paper:
    paper = Paper(title=title, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def make_item(
    session: AsyncSession,
    paper: Paper,
    *,
    state: QueueItemState = QueueItemState.QUEUED,
    kind: QueueItemKind = QueueItemKind.PROCESS,
    priority: int = 10,
    start_step: StepName | None = None,
    attempts: int = 0,
    last_error: str | None = None,
    not_before: datetime | None = None,
    heartbeat_at: datetime | None = None,
    current_step: StepName | None = None,
    enqueued_by: UUID | None = None,
    steps: list[StepName] | None = None,
    enqueued_at: datetime | None = None,
) -> QueueItem:
    item = QueueItem(
        paper_id=paper.id,
        kind=kind,
        state=state,
        priority=priority,
        start_step=start_step,
        attempts=attempts,
        last_error=last_error,
        not_before=not_before,
        heartbeat_at=heartbeat_at,
        current_step=current_step,
        enqueued_by=enqueued_by,
        steps=steps,
        enqueued_at=enqueued_at,
        started_at=datetime.now(UTC) if state == QueueItemState.RUNNING else None,
    )
    session.add(item)
    await session.flush()
    return item


async def get_item(session: AsyncSession, item_id: UUID) -> QueueItem:
    return (await session.execute(select(QueueItem).where(QueueItem.id == item_id))).scalar_one()


async def get_paper(session: AsyncSession, paper_id: UUID) -> Paper:
    return (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


def paper_kwargs(tag: str | None = None, **extra: object) -> dict[str, object]:
    """Unique-ish paper attributes so committed-test rows are easy to find and clean up."""
    suffix = tag or uuid.uuid4().hex[:8]
    kwargs: dict[str, object] = {
        "title": f"T6 test paper {suffix}",
        "doi": f"10.5555/t6-{suffix}",
        "status": PaperStatus.QUEUED,
    }
    kwargs.update(extra)
    return kwargs
