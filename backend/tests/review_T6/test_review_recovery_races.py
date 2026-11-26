"""Review tests for crash recovery vs. a merely slow owner (T6).

The scenario the task asks about: a dispatcher's heartbeat goes stale while the process is
still alive (long step, blocked heartbeat task, event-loop hiccup). Another process reclaims the
``running`` item and re-claims it. Can the original owner then keep running steps of an item it
no longer owns — i.e. can a step run twice?

Also: the heartbeat is supposed to prove liveness every 10 s (design §6.7), but the step
transaction holds ``FOR UPDATE`` on the item row for the whole step, so the heartbeat task's
``UPDATE`` blocks for the duration of the step. These tests show a step longer than
``stale_heartbeat_s`` makes a live worker look dead, and that recovery then stalls all claiming
(because the blocked recovery holds the claim advisory lock).
"""

import asyncio
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import QueueItemKind, QueueItemState
from paperz.contracts.pipeline import PIPELINE_ORDER, StepContext, StepName, StepResult
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import FakeStep, fake_steps
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

# heartbeat effectively disabled for the "owner" dispatcher: we drive the interleaving by hand
CFG = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def _enqueue(sm: async_sessionmaker[AsyncSession], paper_id: UUID) -> UUID:
    async with sm() as session, session.begin():
        return await PgEnqueuer(session)(
            paper_id=paper_id,
            kind=QueueItemKind.PROCESS,
            priority=10,
            depth=0,
            exploration_run_id=None,
            enqueued_by=None,
        )


def _recording_steps(calls: list[StepName], delay_s: float = 0.05) -> dict[StepName, FakeStep]:
    def handler(name: StepName) -> Any:
        async def run(ctx: StepContext) -> StepResult:
            calls.append(name)
            await asyncio.sleep(delay_s)
            return StepResult.proceed()

        return run

    return fake_steps(**{name: handler(name) for name in PIPELINE_ORDER})


async def test_stale_reclaim_while_owner_alive_must_not_double_run_steps(
    committed_db: CommittedDB,
) -> None:
    """Owner A is between steps when its heartbeat looks stale; dispatcher B recovers and
    re-claims the item. A must notice it no longer owns the item and stop; each step may run
    at most once."""
    paper = await committed_db.new_paper(**paper_kwargs("review-double-run"))
    sm = committed_db.sm
    item_id = await _enqueue(sm, paper.id)

    calls: list[StepName] = []
    steps = _recording_steps(calls)
    pipeline_a = Pipeline(steps)
    disp_a = Dispatcher(sm, pipeline_a, CFG)
    assert await disp_a.claim_next() == item_id

    pipeline_b = Pipeline(steps)
    disp_b = Dispatcher(sm, pipeline_b, CFG)
    hook: dict[str, Any] = {"fired": False, "task_b": None}

    async def should_continue() -> bool:
        if not hook["fired"]:
            hook["fired"] = True
            return True
        # Second call (before step 2): A's heartbeat is stale (e.g. the heartbeat task was
        # blocked on the step's row lock). B recovers the item and re-claims it, then starts
        # working on it too.
        async with sm() as session, session.begin():
            await session.execute(
                text(
                    "UPDATE queue_items SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"
                ),
                {"id": item_id},
            )
        assert await disp_b.recover_stale_running() == 1
        assert await disp_b.claim_next() == item_id
        hook["task_b"] = asyncio.create_task(pipeline_b.run_item(sm, item_id))
        await asyncio.sleep(0.3)  # let B get into its first step transaction
        return True

    await pipeline_a.run_item(sm, item_id, should_continue=should_continue)
    task_b = hook["task_b"]
    assert isinstance(task_b, asyncio.Task)
    await asyncio.wait_for(task_b, timeout=10)

    counts = Counter(calls)
    assert sum(counts.values()) == 5, f"expected each of the 5 steps once, got {dict(counts)}"
    assert all(c == 1 for c in counts.values()), (
        f"steps ran more than once after the item was reclaimed by another process: {dict(counts)}"
    )
    async with sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one()
    assert item.state is QueueItemState.DONE


async def test_heartbeat_is_refreshed_while_a_step_is_running(
    committed_db: CommittedDB,
) -> None:
    """Design §6.7: the heartbeat column is updated every 10 s to prove the worker is alive.
    While a step runs (its transaction holds ``FOR UPDATE`` on the item row), the heartbeat
    task must still be able to refresh ``heartbeat_at`` — otherwise any step longer than
    ``stale_heartbeat_s`` (30 s; LLM steps routinely take that long) makes a live worker look
    dead and its item gets reclaimed."""
    paper = await committed_db.new_paper(**paper_kwargs("review-heartbeat"))
    sm = committed_db.sm
    item_id = await _enqueue(sm, paper.id)

    step_started = asyncio.Event()
    release = asyncio.Event()

    async def slow_resolve(ctx: StepContext) -> StepResult:
        step_started.set()
        await release.wait()
        return StepResult.proceed()

    steps = fake_steps(resolve=slow_resolve)
    cfg = DispatcherConfig(
        poll_interval_s=0.02,
        heartbeat_interval_s=0.1,
        stale_heartbeat_s=30.0,
        recover_interval_s=3600.0,
    )
    dispatcher = Dispatcher(sm, Pipeline(steps), cfg)
    assert await dispatcher.claim_next() == item_id
    task = asyncio.create_task(dispatcher.process_claimed(item_id))
    try:
        await asyncio.wait_for(step_started.wait(), timeout=5)
        await asyncio.sleep(0.5)  # five heartbeat intervals pass while the step is in its tx
        async with sm() as session:
            hb = (
                await session.execute(select(QueueItem.heartbeat_at).where(QueueItem.id == item_id))
            ).scalar_one()
        assert hb is not None
        age_s = (datetime.now(UTC) - hb).total_seconds()
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=10)
    assert age_s < 0.3, (
        f"heartbeat_at was not refreshed while the step ran: age {age_s:.2f}s with "
        "heartbeat_interval_s=0.1 (the heartbeat UPDATE blocks on the step's row lock)"
    )


async def test_blocked_recovery_must_not_stall_claiming_in_other_processes(
    committed_db: CommittedDB,
) -> None:
    """Recovery takes the claim advisory lock and then UPDATEs stale ``running`` rows. If one
    of those rows is locked by a live step transaction, the recovery blocks **while holding the
    advisory lock**, so every other dispatcher's ``claim_next`` stalls behind it."""
    papers = [await committed_db.new_paper(**paper_kwargs(f"review-stall-{i}")) for i in range(2)]
    sm = committed_db.sm
    async with sm() as session, session.begin():
        for p in papers:
            await PgEnqueuer(session)(
                paper_id=p.id,
                kind=QueueItemKind.PROCESS,
                priority=10,
                depth=0,
                exploration_run_id=None,
                enqueued_by=None,
            )
        await session.execute(
            text("UPDATE queue_state SET paused = false, concurrency = 2 WHERE id = true")
        )
    async with sm() as session, session.begin():
        items = (
            (await session.execute(select(QueueItem).order_by(QueueItem.enqueued_at)))
            .scalars()
            .all()
        )
        stale_item, claimable_item = items[0], items[1]
        await session.execute(
            text(
                "UPDATE queue_items SET state = 'running', started_at = now(), "
                "heartbeat_at = now() - interval '1 hour' WHERE id = :id"
            ),
            {"id": stale_item.id},
        )

    # a "step transaction" of the (live but stale-looking) owner holds the row lock
    locker = sm()
    await locker.execute(select(QueueItem).where(QueueItem.id == stale_item.id).with_for_update())
    recovering = Dispatcher(sm, Pipeline(fake_steps()), CFG)
    rec_task = asyncio.create_task(recovering.recover_stale_running())
    try:
        await asyncio.sleep(0.5)  # recovery now blocks on the row lock, holding the advisory lock
        claim_task = asyncio.create_task(Dispatcher(sm, Pipeline(fake_steps()), CFG).claim_next())
        stalled = False
        try:
            claimed = await asyncio.wait_for(claim_task, timeout=2.0)
        except TimeoutError:
            stalled = True
            claim_task.cancel()
    finally:
        await locker.rollback()
        await locker.close()
        await asyncio.wait_for(rec_task, timeout=5)
    assert not stalled, (
        "claim_next stalled for >2s behind a recovery that was blocked on a row lock while "
        "holding the claim advisory lock"
    )
    assert claimed == claimable_item.id
