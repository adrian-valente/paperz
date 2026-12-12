"""Claim ownership and cancelled runs:

1. ``HEARTBEAT_SQL`` matches the claim epoch, so the *old* owner's heartbeat task cannot keep
   refreshing a ``running`` item that was reclaimed and re-claimed by another process (if the
   new owner died, a zombie heartbeat would keep the item looking alive until the old owner's
   current step ends).
"""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import QueueItemKind
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

CFG = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=0.05,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def _enqueue(
    sm: async_sessionmaker[AsyncSession],
    paper_id: UUID,
    *,
    priority: int = 10,
) -> UUID:
    async with sm() as session, session.begin():
        return await PgEnqueuer(session)(
            paper_id=paper_id,
            kind=QueueItemKind.PROCESS,
            priority=priority,
            enqueued_by=None,
        )


async def test_old_owners_heartbeat_must_not_refresh_a_reclaimed_item(
    committed_db: CommittedDB,
) -> None:
    """A claims the item (epoch T1). The heartbeat goes stale, B reclaims and re-claims (epoch
    T2). A's heartbeat task must then be a no-op (the item is not A's anymore); if it kept
    refreshing the row, a dead new owner would never be reclaimed while A's step runs."""
    paper = await committed_db.new_paper(**paper_kwargs("review-hb-epoch"))
    sm = committed_db.sm
    item_id = await _enqueue(sm, paper.id)

    disp_a = Dispatcher(sm, Pipeline(fake_steps()), CFG)
    assert await disp_a.claim_next() == item_id
    disp_b = Dispatcher(sm, Pipeline(fake_steps()), CFG)

    # A's heartbeat goes stale; B reclaims and re-claims the item (new epoch)
    async with sm() as session, session.begin():
        await session.execute(
            text("UPDATE queue_items SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
            {"id": item_id},
        )
    assert await disp_b.recover_stale_running() == 1
    assert await disp_b.claim_next() == item_id
    # B then dies immediately: its heartbeat is stale again
    async with sm() as session, session.begin():
        await session.execute(
            text("UPDATE queue_items SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
            {"id": item_id},
        )

    # A's heartbeat task wakes up (it is still inside its long step)
    stop = asyncio.Event()
    beat = asyncio.create_task(disp_a._heartbeat_loop(item_id, stop))
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.wait_for(beat, timeout=5)

    async with sm() as session:
        hb = (
            await session.execute(select(QueueItem.heartbeat_at).where(QueueItem.id == item_id))
        ).scalar_one()
    assert hb is not None
    age_s = (datetime.now(UTC) - hb).total_seconds()
    assert age_s > 3500, (
        f"the old owner's heartbeat refreshed the re-claimed item (age {age_s:.1f}s): "
        "HEARTBEAT_SQL must also match the claim epoch (started_at)"
    )
