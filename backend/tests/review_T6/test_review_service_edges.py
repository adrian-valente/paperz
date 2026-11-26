"""Review tests for the queue service edge cases (T6): retry vs. the one-open-item invariant,
drop of a running item, and the overview's "next items" vs. the dispatcher's claim filter."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.queue import service
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import CommittedDB, make_item, make_paper, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_queue_support import db_sm as db_sm  # fixture re-export

pytestmark = pytest.mark.db

CFG = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def test_retry_failed_item_while_another_open_item_exists_for_the_paper(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Realistic sequence: a paper's item failed; the user re-adds the paper, which inserts a
    NEW open item (the failed one is terminal, so the partial unique index allows it). Clicking
    "retry" on the old failed item must then fail cleanly with ``ValueError`` (API: 409), not
    blow up with an unhandled unique-index violation (API: 500)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        failed = await make_item(
            session, paper, state=QueueItemState.FAILED, attempts=3, last_error="boom"
        )
        # the paper was re-added while the old item was already failed -> a second row is legal
        await make_item(session, paper, state=QueueItemState.QUEUED, priority=100)
    with pytest.raises(ValueError, match="open item"):
        async with db_sm() as session, session.begin():
            await service.retry(session, failed.id)


async def test_retry_failed_item_integrity_error_reproduced(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Updated after the T6 review (finding 4): the retry used to raise a raw IntegrityError
    from ``uq_queue_items_open_paper`` (two open rows for one paper, API 500); it must now
    raise ``ValueError`` (API 409) like the sibling test above."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        failed = await make_item(
            session, paper, state=QueueItemState.FAILED, attempts=3, last_error="boom"
        )
        await make_item(session, paper, state=QueueItemState.QUEUED, priority=100)
    with pytest.raises(ValueError, match="open item"):
        async with db_sm() as session, session.begin():
            await service.retry(session, failed.id)


async def test_drop_running_item_succeeds_when_no_step_transaction_holds_the_row(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Between steps, dropping a ``running`` item cancels it (the runner stops at the next step
    boundary)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(
            session, paper, state=QueueItemState.RUNNING, heartbeat_at=datetime.now(UTC)
        )
        dropped = await service.drop(session, item.id)
        assert dropped.state is QueueItemState.CANCELLED


async def test_drop_running_item_cancels_mid_step(
    committed_db: CommittedDB,
) -> None:
    """Updated after the T6 review (finding 5): the documented semantic is now "drop always
    cancels, including a running item". Since the step transaction no longer holds the item
    row lock while the step runs, a drop issued mid-step cancels immediately (no 409), and the
    runner stops at the next step boundary."""
    import asyncio

    from paperz.contracts.pipeline import StepContext, StepResult

    paper = await committed_db.new_paper(**paper_kwargs("review-drop-running"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        item = QueueItem(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.RUNNING,
            priority=10,
            depth=0,
            started_at=datetime.now(UTC),
            heartbeat_at=datetime.now(UTC),
        )
        session.add(item)
        await session.flush()
        item_id = item.id

    step_started = asyncio.Event()
    release = asyncio.Event()

    async def slow_resolve(ctx: StepContext) -> StepResult:
        step_started.set()
        await release.wait()
        return StepResult.proceed()

    steps = fake_steps(resolve=slow_resolve)
    dispatcher = Dispatcher(sm, Pipeline(steps), CFG)
    task = asyncio.create_task(dispatcher.process_claimed(item_id))
    try:
        await asyncio.wait_for(step_started.wait(), timeout=5)
        # mid-step (the step transaction holds no row lock anymore): drop cancels immediately
        async with sm() as session, session.begin():
            dropped = await service.drop(session, item_id)
        assert dropped.state is QueueItemState.CANCELLED
        assert dropped.finished_at is not None
    finally:
        release.set()
        await asyncio.wait_for(task, timeout=10)
    async with sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.id == item_id))
        ).scalar_one()
    assert item.state is QueueItemState.CANCELLED
    # the runner stopped at the step boundary: no further steps ran
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE]


async def test_next_items_matches_the_dispatchers_claim_filter(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """``_next_items`` uses the same filter and order as the dispatcher's claim, including the
    ``not_before`` skip (retry backoff / defer). Updated after the T6 review (finding 6): the
    overview used to list backing-off items first."""
    async with db_sm() as session, session.begin():
        p_backoff = await make_paper(session, title="backing-off")
        p_now = await make_paper(session, title="claimable-now")
        await make_item(
            session,
            p_backoff,
            priority=100,
            not_before=datetime.now(UTC) + timedelta(hours=1),
        )
        await make_item(session, p_now, priority=10)
        overview = await service.get_overview(session)
        titles = [i.paper.title for i in overview.next_items]
    dispatcher = Dispatcher(db_sm, Pipeline(fake_steps()), CFG)
    claimed = await dispatcher.claim_next()
    assert claimed is not None
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
    by_id = {i.id: i for i in items}
    # what the dispatcher actually claims next:
    assert by_id[claimed].paper_id == p_now.id
    # what the overview shows as next: the backing-off item is skipped, like the claim does
    assert titles == ["claimable-now"]


async def test_bump_parked_item_makes_it_claimable_before_higher_priority_queued(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """bump is allowed on parked items (non-terminal); a parked item is never claimed, so a
    bumped parked item still must not be claimed — sanity check of the state filter."""
    async with db_sm() as session, session.begin():
        p_parked = await make_paper(session, title="parked")
        p_queued = await make_paper(session, title="queued")
        parked = await make_item(session, p_parked, state=QueueItemState.PARKED, priority=10)
        await make_item(session, p_queued, priority=20)
        await service.bump(session, parked.id)
    dispatcher = Dispatcher(db_sm, Pipeline(fake_steps()), CFG)
    claimed = await dispatcher.claim_next()
    assert claimed is not None
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
    by_id = {i.id: i for i in items}
    assert by_id[claimed].paper_id == p_queued.id
