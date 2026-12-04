"""Tests for the dispatcher loop (``paperz.queue.dispatcher.Dispatcher``): claim order,
``not_before``, pause, the cross-process concurrency cap, ``SKIP LOCKED``, exploration-run
filtering, stale-``running`` recovery, heartbeats and the pause-mid-item semantics.

The real multi-process tests (2+ OS processes against committed data) live in
``test_queue_multiprocess.py``.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
)
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.models.papers import Paper
from paperz.models.queue import ExplorationRun, QueueItem, QueueState
from paperz.pipeline.base import Pipeline
from paperz.queue import service
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import (
    TEST_POLL,
    CommittedDB,
    get_item,
    make_item,
    make_paper,
    paper_kwargs,
)
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_queue_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db


def make_dispatcher(
    db_sm: async_sessionmaker[AsyncSession],
    pipeline: Pipeline | None = None,
    **cfg: float,
) -> Dispatcher:
    config = DispatcherConfig(
        poll_interval_s=0.02,
        heartbeat_interval_s=cfg.get("heartbeat_interval_s", 3600.0),
        stale_heartbeat_s=cfg.get("stale_heartbeat_s", 30.0),
        recover_interval_s=cfg.get("recover_interval_s", 3600.0),
    )
    return Dispatcher(db_sm, pipeline or Pipeline(fake_steps()), config)


def make_dispatcher_committed(sm: async_sessionmaker[AsyncSession], **cfg: float) -> Dispatcher:
    config = DispatcherConfig(
        poll_interval_s=0.02,
        heartbeat_interval_s=cfg.get("heartbeat_interval_s", 3600.0),
        stale_heartbeat_s=cfg.get("stale_heartbeat_s", 30.0),
        recover_interval_s=cfg.get("recover_interval_s", 3600.0),
    )
    return Dispatcher(sm, Pipeline(fake_steps()), config)


#: Generous safety deadline for condition waits below. The tests pass as soon as the *condition*
#: holds, never after a fixed delay, so a loaded CI machine cannot flake them — the deadline only
#: bounds a genuinely stuck loop (T42: this file used to fail intermittently in CI because it
#: slept on real time and asserted on wall-clock freshness).
CONDITION_TIMEOUT_S = 30.0


async def wait_until(
    predicate: Callable[[], bool | Awaitable[bool]], timeout_s: float = CONDITION_TIMEOUT_S
) -> None:
    """Wait until ``predicate()`` (sync or async) holds; polls every 10 ms. Raises after
    ``timeout_s`` — the pass condition is the predicate, not the elapsed time."""
    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        result = predicate()
        if inspect.isawaitable(result):
            result = await result
        if result:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached in time")


async def set_queue_state(
    db_sm: async_sessionmaker[AsyncSession],
    *,
    paused: bool | None = None,
    concurrency: int | None = None,
) -> None:
    async with db_sm() as session, session.begin():
        qs = (await session.execute(select(QueueState))).scalar_one()
        if paused is not None:
            qs.paused = paused
        if concurrency is not None:
            qs.concurrency = concurrency


async def set_queue_state_committed(
    sm: async_sessionmaker[AsyncSession], *, concurrency: int
) -> None:
    async with sm() as session, session.begin():
        qs = (await session.execute(select(QueueState))).scalar_one()
        qs.concurrency = concurrency


async def test_claim_order_priority_depth_fifo(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        p_low = await make_paper(session, title="low")
        p_high = await make_paper(session, title="high")
        p_same1 = await make_paper(session, title="same1")
        p_same2 = await make_paper(session, title="same2")
        p_deep = await make_paper(session, title="deep")
        # same priority 40: depth 1 before depth 2; FIFO within equal (priority, depth)
        base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)
        await make_item(
            session, p_low, priority=10, depth=1, enqueued_at=base + timedelta(seconds=4)
        )
        await make_item(
            session, p_high, priority=100, depth=5, enqueued_at=base + timedelta(seconds=3)
        )
        await make_item(session, p_same1, priority=40, depth=1, enqueued_at=base)
        await make_item(
            session, p_same2, priority=40, depth=1, enqueued_at=base + timedelta(seconds=1)
        )
        await make_item(
            session, p_deep, priority=40, depth=2, enqueued_at=base + timedelta(seconds=2)
        )
    await set_queue_state(db_sm, concurrency=10)  # claim several in one test
    dispatcher = make_dispatcher(db_sm)
    order = [await dispatcher.claim_next() for _ in range(5)]
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
    by_paper = {i.paper_id: i.id for i in items}
    assert order == [
        by_paper[p_high.id],
        by_paper[p_same1.id],
        by_paper[p_same2.id],
        by_paper[p_deep.id],
        by_paper[p_low.id],
    ]


async def test_claim_skips_not_before_in_the_future(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        p1 = await make_paper(session, title="later")
        p2 = await make_paper(session, title="now")
        await make_item(
            session, p1, priority=100, not_before=datetime.now(UTC) + timedelta(hours=1)
        )
        await make_item(
            session, p2, priority=10, not_before=datetime.now(UTC) - timedelta(seconds=1)
        )
    dispatcher = make_dispatcher(db_sm)
    claimed = await dispatcher.claim_next()
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
    assert claimed == next(i.id for i in items if i.priority == 10)


async def test_claim_skips_items_of_paused_exploration_runs(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        seed = await make_paper(session, title="seed")
        p_active = await make_paper(session, title="active-run")
        p_paused = await make_paper(session, title="paused-run")
        run_active = ExplorationRun(
            seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE
        )
        run_paused = ExplorationRun(
            seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.PAUSED
        )
        session.add_all([run_active, run_paused])
        await session.flush()
        await make_item(session, p_active, priority=10, exploration_run_id=run_active.id)
        await make_item(session, p_paused, priority=100, exploration_run_id=run_paused.id)
    dispatcher = make_dispatcher(db_sm)
    claimed = await dispatcher.claim_next()
    async with db_sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == claimed))
        ).scalar_one()
    assert item.priority == 10  # the paused run's item is skipped despite higher priority


async def test_paused_queue_claims_nothing(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)
    await set_queue_state(db_sm, paused=True)
    dispatcher = make_dispatcher(db_sm)
    assert await dispatcher.claim_next() is None


async def test_concurrency_cap_blocks_claiming_when_running_count_reached(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        p1 = await make_paper(session, title="running")
        p2 = await make_paper(session, title="queued")
        await make_item(session, p1, state=QueueItemState.RUNNING, heartbeat_at=datetime.now(UTC))
        await make_item(session, p2, priority=10)
    await set_queue_state(db_sm, concurrency=1)
    dispatcher = make_dispatcher(db_sm)
    assert await dispatcher.claim_next() is None
    await set_queue_state(db_sm, concurrency=2)
    assert (await dispatcher.claim_next()) is not None


async def test_claim_uses_skip_locked(committed_db: CommittedDB) -> None:
    """A row locked by another transaction (here: an open transaction on a second pooled
    connection) is skipped; the next free item is claimed."""
    p1 = await committed_db.new_paper(**paper_kwargs("skip-locked"))
    p2 = await committed_db.new_paper(**paper_kwargs("skip-free"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        i1 = QueueItem(paper_id=p1.id, kind=QueueItemKind.PROCESS, priority=100, depth=0)
        i2 = QueueItem(paper_id=p2.id, kind=QueueItemKind.PROCESS, priority=10, depth=0)
        session.add_all([i1, i2])
        await session.flush()
        i1_id, i2_id = i1.id, i2.id
    await set_queue_state_committed(sm, concurrency=2)

    # "another claimer" holds a lock on the high-priority row in an open transaction
    async with sm() as locker:
        await locker.execute(select(QueueItem).where(QueueItem.id == i1_id).with_for_update())
        dispatcher = Dispatcher(sm, Pipeline(fake_steps()), TEST_POLL)
        claimed = await dispatcher.claim_next()
        assert claimed == i2_id
        await locker.rollback()


async def test_recover_stale_running_resets_only_stale_items(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        p_stale = await make_paper(session, title="stale")
        p_fresh = await make_paper(session, title="fresh")
        p_null = await make_paper(session, title="null-hb")
        await make_item(
            session,
            p_stale,
            state=QueueItemState.RUNNING,
            current_step=StepName.PARSE,
            heartbeat_at=datetime.now(UTC) - timedelta(seconds=120),
        )
        await make_item(
            session,
            p_fresh,
            state=QueueItemState.RUNNING,
            current_step=StepName.PARSE,
            heartbeat_at=datetime.now(UTC),
        )
        await make_item(session, p_null, state=QueueItemState.RUNNING, heartbeat_at=None)
    dispatcher = make_dispatcher(db_sm, stale_heartbeat_s=30.0)
    reclaimed = await dispatcher.recover_stale_running()
    assert reclaimed == 2
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
    by_title = {i.paper_id: i for i in items}
    async with db_sm() as session:
        papers = (await session.execute(select(Paper))).scalars().all()
    title_by_id = {p.id: p.title for p in papers}
    assert (
        by_title[next(pid for pid, t in title_by_id.items() if t == "stale")].state
        is QueueItemState.QUEUED
    )
    assert (
        by_title[next(pid for pid, t in title_by_id.items() if t == "stale")].current_step is None
    )
    assert (
        by_title[next(pid for pid, t in title_by_id.items() if t == "fresh")].state
        is QueueItemState.RUNNING
    )
    assert (
        by_title[next(pid for pid, t in title_by_id.items() if t == "null-hb")].state
        is QueueItemState.QUEUED
    )


async def test_heartbeat_loop_updates_heartbeat_until_item_leaves_running(
    committed_db: CommittedDB,
) -> None:
    """The heartbeat loop refreshes ``heartbeat_at`` while the item is ``running`` and stops by
    itself (rowcount 0) once the item leaves ``running``.

    Deterministic (T42): the test waits on *conditions* (the heartbeat actually changed; the loop
    task actually finished), never on a fixed sleep or a wall-clock freshness window — under CI
    load the old ``sleep(0.2)`` + "fresh within 10 s" + ``wait_for(task, 2)`` flaked.
    """
    paper = await committed_db.new_paper(**paper_kwargs("heartbeat"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        item = QueueItem(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.RUNNING,
            priority=10,
            depth=0,
            started_at=datetime.now(UTC),
            heartbeat_at=datetime.now(UTC) - timedelta(seconds=60),
        )
        session.add(item)
        await session.flush()
        item_id = item.id
        old_heartbeat = item.heartbeat_at
        assert old_heartbeat is not None
    dispatcher = make_dispatcher_committed(sm, heartbeat_interval_s=0.01)
    stop = asyncio.Event()
    async with sm() as session:
        epoch = (
            await session.execute(select(QueueItem.started_at).where(QueueItem.id == item_id))
        ).scalar_one()
    task = asyncio.create_task(dispatcher._heartbeat_loop(item_id, stop, epoch))

    async def heartbeat_refreshed() -> bool:
        async with sm() as session:
            hb = (
                await session.execute(select(QueueItem.heartbeat_at).where(QueueItem.id == item_id))
            ).scalar_one()
        return hb is not None and hb > old_heartbeat

    # condition: the loop refreshed the (60 s stale) heartbeat at least once
    await wait_until(heartbeat_refreshed)
    async with sm() as session:
        fresh = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one()
        assert fresh.heartbeat_at is not None
        assert fresh.heartbeat_at > old_heartbeat
    # item finished meanwhile: the loop stops by itself (rowcount 0)
    async with sm() as session, session.begin():
        await session.execute(
            text("UPDATE queue_items SET state = 'done', heartbeat_at = NULL WHERE id = :id"),
            {"id": item_id},
        )
    # condition: the loop task actually terminated
    await wait_until(lambda: task.done())
    assert task.result() is None


async def test_run_once_processes_items_in_claim_order(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        papers = [await make_paper(session, title=f"p{i}") for i in range(3)]
        for i, p in enumerate(papers):
            await make_item(session, p, priority=10 + i)
    steps = fake_steps()
    dispatcher = make_dispatcher(db_sm, pipeline=Pipeline(steps))
    for _ in range(3):
        assert await dispatcher.run_once()
    assert not await dispatcher.run_once()  # queue drained
    ran = [c.paper_id for step in steps.values() for c in step.calls if c.step is StepName.RESOLVE]
    async with db_sm() as session:
        papers_now = (await session.execute(select(Paper))).scalars().all()
    title_by_id = {p.id: p.title for p in papers_now}
    assert [title_by_id[pid] for pid in ran] == ["p2", "p1", "p0"]  # priority desc
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
        assert all(it.state is QueueItemState.DONE for it in items)
        for it in items:
            assert (await get_item(session, it.id)).finished_at is not None


async def test_pause_mid_item_requeues_after_current_step(
    committed_db: CommittedDB,
) -> None:
    """Pause while a step is running (real committed data, two connections): the step finishes,
    the item goes back to queued, and no further items are claimed while paused."""
    p1 = await committed_db.new_paper(**paper_kwargs("pause-first", status=PaperStatus.QUEUED))
    p2 = await committed_db.new_paper(**paper_kwargs("pause-second", status=PaperStatus.QUEUED))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        item1 = QueueItem(paper_id=p1.id, kind=QueueItemKind.PROCESS, priority=100, depth=0)
        item2 = QueueItem(paper_id=p2.id, kind=QueueItemKind.PROCESS, priority=10, depth=0)
        session.add_all([item1, item2])
        await session.flush()
        item1_id = item1.id

    step_gate = asyncio.Event()

    async def blocking_resolve(ctx: StepContext) -> StepResult:
        await step_gate.wait()
        return StepResult.proceed()

    steps = fake_steps(resolve=blocking_resolve)
    config = DispatcherConfig(
        poll_interval_s=0.05,
        heartbeat_interval_s=0.1,
        stale_heartbeat_s=30.0,
        recover_interval_s=3600.0,
    )
    dispatcher = Dispatcher(sm, Pipeline(steps), config)
    stop = asyncio.Event()
    task = asyncio.create_task(dispatcher.run(stop))

    async def wait_for(
        predicate: Callable[[QueueItem], bool], timeout_s: float = CONDITION_TIMEOUT_S
    ) -> None:
        async def check() -> bool:
            async with sm() as session:
                item = (
                    await session.execute(select(QueueItem).where(QueueItem.id == item1_id))
                ).scalar_one()
            return predicate(item)

        await wait_until(check, timeout_s=timeout_s)

    # wait until the first item is running its first step
    def is_running_resolve(item: QueueItem) -> bool:
        return item.state is QueueItemState.RUNNING and item.current_step is StepName.RESOLVE

    await wait_for(is_running_resolve)
    # pause the queue, then let the current step finish
    async with sm() as session, session.begin():
        await service.pause(session, reason="test pause")
    step_gate.set()
    # the runner requeues the item (paused) instead of running the next step
    await wait_for(lambda item: item.state is QueueItemState.QUEUED)
    # While paused no claim can happen at all (``claim_next`` returns None — see
    # test_paused_queue_claims_nothing), so these states are monotone: they cannot flip later,
    # and asserting them right away cannot race the dispatcher (T42: no fixed sleep here).
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE]  # only the current step ran
    async with sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == item1_id))
        ).scalar_one()
        assert item.state is QueueItemState.QUEUED
        assert item.current_step is None
        other = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == p2.id))
        ).scalar_one()
        assert other.state is QueueItemState.QUEUED  # never claimed while paused
    stop.set()
    await wait_until(lambda: task.done())
    # resume: the item is picked up again and completes
    async with sm() as session, session.begin():
        await service.resume(session)
    stop2 = asyncio.Event()
    task2 = asyncio.create_task(dispatcher.run(stop2))
    await wait_for(lambda item: item.state is QueueItemState.DONE)
    stop2.set()
    await wait_until(lambda: task2.done())
    ran = [c.step for step in steps.values() for c in step.calls]
    # resolve ran once (it committed before the pause requeue); the resumed run continues
    # from pdf_search thanks to papers.last_completed_step
    assert ran == [
        StepName.RESOLVE,
        StepName.PDF_SEARCH,
        StepName.PARSE,
        StepName.ANALYZE,
        StepName.EXPLORE,
    ]


async def test_resume_after_pause_claims_again(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)
    await set_queue_state(db_sm, paused=True)
    dispatcher = make_dispatcher(db_sm)
    assert await dispatcher.claim_next() is None
    async with db_sm() as session, session.begin():
        await service.resume(session)
    assert (await dispatcher.claim_next()) is not None


async def test_cancelled_exploration_run_stops_the_running_item_after_current_step(
    committed_db: CommittedDB,
) -> None:
    """Nit 9: ``should_continue`` also stops a running item whose exploration run was
    cancelled — after the current step, the item goes back to queued."""
    import asyncio

    from paperz.contracts.pipeline import StepContext, StepResult

    seed = await committed_db.new_paper(**paper_kwargs("cancel-run-seed", is_seed=True))
    paper = await committed_db.new_paper(**paper_kwargs("cancel-run-paper"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
        session.add(run)
        await session.flush()
        run_id = run.id
        item = QueueItem(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.RUNNING,
            priority=10,
            depth=1,
            started_at=datetime.now(UTC),
            heartbeat_at=datetime.now(UTC),
            exploration_run_id=run.id,
        )
        session.add(item)
        await session.flush()
        item_id = item.id

    step_started = asyncio.Event()
    release = asyncio.Event()

    async def blocking_resolve(ctx: StepContext) -> StepResult:
        step_started.set()
        await release.wait()
        return StepResult.proceed()

    steps = fake_steps(resolve=blocking_resolve)
    dispatcher = Dispatcher(sm, Pipeline(steps), TEST_POLL)
    task = asyncio.create_task(dispatcher.process_claimed(item_id))
    try:
        await wait_until(step_started.is_set)
        # cancel the run while the item's first step is running
        async with sm() as session, session.begin():
            await service.cancel_run(session, run_id)
    finally:
        release.set()
        await wait_until(lambda: task.done())
        result = task.result()
    assert result is QueueItemState.QUEUED
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE]  # stopped after the current step
    async with sm() as session:
        fresh = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one()
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.current_step is None
