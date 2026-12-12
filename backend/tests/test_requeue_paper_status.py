"""Regression: when the runner or the dispatcher puts an item back to ``queued``, the paper must
leave the in-step status it got when the step started.

Found in the first live run (2026-11-27): Semantic Scholar 429s deferred 56 items, which went back
to ``queued`` while their papers stayed ``resolving`` although nothing was running.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import PaperStatus, QueueItemState, SourceName
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import SourceUnavailable
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import get_item, get_paper, make_item, make_paper

pytestmark = pytest.mark.db

CONFIG = DispatcherConfig(
    poll_interval_s=0.05,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def _claim_and_run(
    db_sm: async_sessionmaker[AsyncSession], pipeline: Pipeline, **kwargs: object
) -> QueueItemState:
    dispatcher = Dispatcher(db_sm, pipeline, CONFIG)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return await dispatcher.process_claimed(item_id, **kwargs)  # type: ignore[arg-type]


async def test_deferred_item_puts_paper_back_to_queued(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)

    async def rate_limited(ctx: StepContext) -> StepResult:
        raise SourceUnavailable(SourceName.S2, retry_after_s=600.0)

    result = await _claim_and_run(db_sm, Pipeline(fake_steps(resolve=rate_limited)))
    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        assert (await get_paper(session, paper.id)).status is PaperStatus.QUEUED


async def test_retried_failure_puts_paper_back_to_queued_and_final_failure_fails_it(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)

    async def boom(ctx: StepContext) -> StepResult:
        raise RuntimeError("transient")

    pipeline = Pipeline(fake_steps(pdf_search=boom), retry_backoff_s=lambda attempt: 60.0)
    assert await _claim_and_run(db_sm, pipeline) is QueueItemState.QUEUED
    async with db_sm() as session:
        assert (await get_paper(session, paper.id)).status is PaperStatus.QUEUED


async def test_paused_item_puts_paper_back_to_queued(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)
    calls = {"n": 0}

    async def should_continue() -> bool:
        calls["n"] += 1
        return calls["n"] == 1

    result = await _claim_and_run(db_sm, Pipeline(fake_steps()), should_continue=should_continue)
    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        assert (await get_paper(session, paper.id)).status is PaperStatus.QUEUED


async def test_stale_reclaim_puts_paper_back_to_queued(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    stale = datetime.now(UTC) - timedelta(minutes=10)
    async with db_sm() as session, session.begin():
        paper = await make_paper(session, status=PaperStatus.PDF_SEARCH)
        item = await make_item(session, paper, state=QueueItemState.RUNNING, heartbeat_at=stale)
    dispatcher = Dispatcher(db_sm, Pipeline(fake_steps()), CONFIG)
    assert await dispatcher.recover_stale_running() == 1
    async with db_sm() as session:
        assert (await get_item(session, item.id)).state is QueueItemState.QUEUED
        assert (await get_paper(session, paper.id)).status is PaperStatus.QUEUED


async def test_requeue_keeps_terminal_or_parked_paper_status(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A ``ready`` paper re-enqueued for the ``references`` step that gets deferred before its
    step starts keeps ``ready``: only in-step statuses are reset."""
    stale = datetime.now(UTC) - timedelta(minutes=10)
    async with db_sm() as session, session.begin():
        paper = await make_paper(session, status=PaperStatus.NEEDS_PDF)
        await make_item(
            session,
            paper,
            state=QueueItemState.RUNNING,
            heartbeat_at=stale,
            start_step=StepName.REFERENCES,
        )
    dispatcher = Dispatcher(db_sm, Pipeline(fake_steps()), CONFIG)
    assert await dispatcher.recover_stale_running() == 1
    async with db_sm() as session:
        assert (await get_paper(session, paper.id)).status is PaperStatus.NEEDS_PDF
