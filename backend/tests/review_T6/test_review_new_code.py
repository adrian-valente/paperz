"""Re-review tests attacking the NEW code paths added after the first T6 review:

- the claim-epoch ownership check in the runner,
- the step transaction no longer holding the item row lock,
- SKIP LOCKED recovery,
- drop-always-cancels,
- the cancelled-run stop in ``process_claimed``.

Two suspected regressions are pinned here:

1. ``HEARTBEAT_SQL`` still has no epoch condition, so the *old* owner's heartbeat task keeps
   refreshing a ``running`` item that was reclaimed and re-claimed by another process. If the
   new owner dies, the old owner's zombie heartbeat keeps the item looking alive (it is only
   stopped when the old owner's ``run_item`` returns, i.e. after its current step).
2. A running item of a cancelled exploration run is requeued (``queued``) but keeps its
   ``exploration_run_id``; ``PgEnqueuer``'s conflict path uses ``COALESCE`` so a later manual
   re-enqueue (``exploration_run_id=None``) does NOT clear it, and the claim filter skips items
   of non-active runs — the paper can never be processed again.
"""

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import ExplorationRunState, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline.base import Pipeline
from paperz.queue import service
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
    depth: int = 0,
    exploration_run_id: UUID | None = None,
) -> UUID:
    async with sm() as session, session.begin():
        return await PgEnqueuer(session)(
            paper_id=paper_id,
            kind=QueueItemKind.PROCESS,
            priority=priority,
            depth=depth,
            exploration_run_id=exploration_run_id,
            enqueued_by=None,
        )


async def test_old_owners_heartbeat_must_not_refresh_a_reclaimed_item(
    committed_db: CommittedDB,
) -> None:
    """A claims the item (epoch T1). The heartbeat goes stale, B reclaims and re-claims (epoch
    T2). A's heartbeat task must then be a no-op (the item is not A's anymore); with the current
    ``HEARTBEAT_SQL`` (no epoch condition) it keeps refreshing the row, so a dead new owner
    would never be reclaimed while A's step runs."""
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


async def test_paper_of_cancelled_run_can_be_readded_and_claimed(
    committed_db: CommittedDB,
) -> None:
    """A running item of a cancelled exploration run stops after its current step and is
    requeued. The paper must still be processable afterwards: when the user re-adds it
    (``exploration_run_id=None``), the re-enqueue must not keep the dead run on the item —
    otherwise the claim filter skips it forever and the paper is stuck."""
    seed = await committed_db.new_paper(**paper_kwargs("review-cancel-seed", is_seed=True))
    paper = await committed_db.new_paper(**paper_kwargs("review-cancel-paper"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
        session.add(run)
        await session.flush()
        run_id = run.id
        await PgEnqueuer(session)(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            enqueued_by=None,
        )
        item_id = (
            await session.execute(select(QueueItem.id).where(QueueItem.paper_id == paper.id))
        ).scalar_one()

    step_started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_resolve(ctx: StepContext) -> StepResult:
        step_started.set()
        await release.wait()
        return StepResult.proceed()

    steps = fake_steps(resolve=blocking_resolve)
    dispatcher = Dispatcher(sm, Pipeline(steps), CFG)
    claimed = await dispatcher._claim()
    assert claimed is not None and claimed[0] == item_id
    task = asyncio.create_task(dispatcher.process_claimed(item_id, claim_started_at=claimed[1]))
    try:
        await asyncio.wait_for(step_started.wait(), timeout=5)
        async with sm() as session, session.begin():
            await service.cancel_run(session, run_id)
    finally:
        release.set()
        result = await asyncio.wait_for(task, timeout=10)
    assert result is QueueItemState.QUEUED  # stopped after the current step, requeued

    # the user re-adds the paper manually (no exploration run, high priority)
    await _enqueue(sm, paper.id, priority=100, depth=0, exploration_run_id=None)

    async with sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one()
        assert item.state is QueueItemState.QUEUED
        assert item.priority == 100

    # ... and the dispatcher must now be able to claim it
    fresh = Dispatcher(sm, Pipeline(fake_steps()), CFG)
    reclaimed = await fresh.claim_next()
    assert reclaimed == item_id, (
        "item of a cancelled run is unclaimable after re-enqueue "
        f"(run_id={item.exploration_run_id}); the paper can never be processed"
    )
