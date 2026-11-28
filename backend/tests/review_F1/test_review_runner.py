"""Adversarial review of F1's ``PermanentStepError`` runner path (task F1 item 2 / base.py).

Checks:
- a permanent step error in ANY step fails the item immediately (attempts stay 0, no backoff);
- the ownership guard: a reclaim mid-step must leave the item alone (not failed by the stale
  owner);
- no regressions in the existing retry/defer semantics (plain exception -> attempts + backoff,
  ``SourceUnavailable`` -> defer without an attempt);
- a permanently failed item can still be re-enqueued manually (retry), i.e. the terminal state
  is consistent with the queue service.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import PaperStatus, QueueItemState, SourceName
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import SourceUnavailable
from paperz.pipeline.base import PermanentStepError, Pipeline
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.fakes import fake_steps
from paperz.queue.service import retry as service_retry
from tests.test_queue_support import (
    TEST_POLL,
    CommittedDB,
    get_item,
    get_paper,
    make_item,
    make_paper,
)
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_queue_support import db_sm as db_sm


@pytest.mark.db
async def test_generic_exception_still_retries_with_backoff_then_fails(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """No regression: a plain exception consumes an attempt and requeues with backoff; at
    MAX_ATTEMPTS the item fails. (PermanentStepError must NOT take this path.)"""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper, state=QueueItemState.RUNNING)

    async def boom(ctx: StepContext) -> StepResult:
        raise ValueError("transient-ish failure")

    pipeline = Pipeline(fake_steps(resolve=boom))
    for expected_attempts in (1, 2, 3):
        state = await pipeline.run_item(db_sm, item.id)
        async with db_sm() as session:
            fresh = await get_item(session, item.id)
            assert fresh.attempts == expected_attempts
            if expected_attempts < 3:
                assert state is QueueItemState.QUEUED
                assert fresh.state is QueueItemState.QUEUED
                assert fresh.not_before is not None  # backoff scheduled
            else:
                assert state is QueueItemState.FAILED
                assert fresh.state is QueueItemState.FAILED
                assert fresh.not_before is None
                assert "ValueError" in (fresh.last_error or "")
        # re-claim for the next round
        async with db_sm() as s2, s2.begin():
            row = await get_item(s2, item.id)
            row.state = QueueItemState.RUNNING
            row.started_at = datetime.now(UTC)


@pytest.mark.db
async def test_source_unavailable_still_defers_without_consuming_attempt(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """No regression: SourceUnavailable defers (queued, not_before set, attempts stay 0)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper, state=QueueItemState.RUNNING)

    async def unavailable(ctx: StepContext) -> StepResult:
        raise SourceUnavailable(SourceName.S2, 30, "rate limited")

    pipeline = Pipeline(fake_steps(resolve=unavailable))
    state = await pipeline.run_item(db_sm, item.id)
    assert state is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.attempts == 0
        assert fresh.not_before is not None
        paper_row = await get_paper(session, paper.id)
        assert paper_row.status is PaperStatus.QUEUED


@pytest.mark.db
async def test_permanent_error_in_a_later_step_fails_immediately(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A PermanentStepError raised by a step other than ``resolve`` (here ``pdf_search``) also
    fails the item on the spot: attempts stay 0, no backoff, paper failed."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper, state=QueueItemState.RUNNING)

    calls: list[StepName] = []

    async def ok(ctx: StepContext) -> StepResult:
        calls.append(StepName.RESOLVE)
        return StepResult.proceed()

    async def blocked(ctx: StepContext) -> StepResult:
        calls.append(StepName.PDF_SEARCH)
        raise PermanentStepError("publisher refused automated access (HTTP 403)")

    pipeline = Pipeline(fake_steps(resolve=ok, pdf_search=blocked))
    state = await pipeline.run_item(db_sm, item.id)
    assert state is QueueItemState.FAILED
    assert calls == [StepName.RESOLVE, StepName.PDF_SEARCH]
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.FAILED
        assert fresh.attempts == 0
        assert fresh.not_before is None
        assert fresh.finished_at is not None
        assert "PermanentStepError" in (fresh.last_error or "")
        paper_row = await get_paper(session, paper.id)
        assert paper_row.status is PaperStatus.FAILED


@pytest.mark.db
async def test_permanent_error_after_mid_step_reclaim_does_not_fail_the_item(
    committed_db: CommittedDB,
) -> None:
    """Ownership guard: if the item was reclaimed (``started_at`` epoch changed) while the step
    ran, the stale owner's PermanentStepError must NOT fail the item — the new owner decides.

    Uses real commits (``committed_db``) so the mid-step reclaim happens on a second connection,
    like a real second worker would."""
    db = committed_db
    async with db.sm() as session, session.begin():
        paper = await make_paper(session)
        db.paper_ids.append(paper.id)
        item = await make_item(session, paper, state=QueueItemState.RUNNING)
    epoch = item.started_at

    async def blocked(ctx: StepContext) -> StepResult:
        # simulate another worker reclaiming the item mid-step: new started_at epoch, committed
        async with db.sm() as other, other.begin():
            row = await get_item(other, item.id)
            row.started_at = datetime.now(UTC)
        raise PermanentStepError("stale owner thinks this is permanent")

    pipeline = Pipeline(fake_steps(resolve=blocked))
    state = await pipeline.run_item(db.sm, item.id)
    async with db.sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.started_at != epoch  # the reclaim happened
        assert fresh.state is QueueItemState.RUNNING  # untouched by the stale owner
        assert fresh.attempts == 0
        assert fresh.last_error is None
        assert state is QueueItemState.RUNNING


@pytest.mark.db
async def test_permanently_failed_item_can_be_retried_via_service(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The terminal state written by the permanent-failure path is consistent with the queue
    service: ``retry`` re-enqueues the failed item (attempts reset, error cleared)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper, state=QueueItemState.RUNNING)

    async def blocked(ctx: StepContext) -> StepResult:
        raise PermanentStepError("refused automated access (HTTP 403)")

    pipeline = Pipeline(fake_steps(resolve=blocked))
    state = await pipeline.run_item(db_sm, item.id)
    assert state is QueueItemState.FAILED

    async with db_sm() as session, session.begin():
        retried = await service_retry(session, item.id)
        assert retried.state is QueueItemState.QUEUED
        assert retried.attempts == 0
        assert retried.last_error is None
        assert retried.not_before is None


@pytest.mark.db
async def test_dispatcher_path_permanent_failure_matches_direct_path(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Through the dispatcher (claim + process_claimed), a PermanentStepError fails the item in
    one pass — the step is not re-run, attempts stay 0."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)

    calls: list[StepName] = []

    async def blocked(ctx: StepContext) -> StepResult:
        calls.append(StepName.RESOLVE)
        raise PermanentStepError("www.cureus.com refused automated access (HTTP 403)")

    pipeline = Pipeline(fake_steps(resolve=blocked))
    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id == item.id
    result = await dispatcher.process_claimed(item_id)
    assert result is QueueItemState.FAILED
    assert calls == [StepName.RESOLVE]  # exactly one attempt, no re-run
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.attempts == 0
        assert fresh.state is QueueItemState.FAILED
