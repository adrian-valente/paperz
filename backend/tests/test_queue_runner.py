"""Tests for the pipeline runner (``paperz.pipeline.base.Pipeline``) with fake steps.

Drives items through the real dispatcher claim + runner against the rolled-back test database:
step progression and ``last_completed_step``, timings, park/done, exceptions with retry
backoff and ``MAX_ATTEMPTS``, ``SourceUnavailable``/defer without consuming an attempt, resume
after a crash, ``start_step``/``steps`` subsets, pause requeue, and enqueue-from-a-step.
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState, SourceName
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.llm import LlmUnavailable
from paperz.contracts.parsing import GrobidUnavailable
from paperz.contracts.pipeline import (
    MAX_ATTEMPTS,
    PIPELINE_ORDER,
    StepContext,
    StepName,
    StepResult,
)
from paperz.contracts.sources import SourceUnavailable
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem, StepTiming
from paperz.pipeline.base import NoopStep, Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import fake_steps
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import get_item, get_paper, make_item, make_paper

pytestmark = pytest.mark.db

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.05,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def claim(db_sm: async_sessionmaker[AsyncSession]) -> object:
    dispatcher = Dispatcher(db_sm, Pipeline(fake_steps()), NO_BACKOFF)
    return await dispatcher.claim_next()


async def claim_and_run(
    db_sm: async_sessionmaker[AsyncSession],
    pipeline: Pipeline,
    *,
    should_continue: Callable[[], Awaitable[bool]] | None = None,
) -> QueueItemState:
    dispatcher = Dispatcher(db_sm, pipeline, NO_BACKOFF)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return await dispatcher.process_claimed(item_id, should_continue=should_continue)


async def test_full_run_marks_item_done_paper_ready_and_records_timings(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)
    steps = fake_steps()
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.DONE
    async with db_sm() as session:
        item = await get_item(session, item.id)
        paper = await get_paper(session, paper.id)
        assert item.state is QueueItemState.DONE
        assert item.finished_at is not None
        assert item.current_step is None
        assert item.started_at is None
        assert paper.status is PaperStatus.READY
        assert paper.last_completed_step is StepName.EXPLORE
        timings = (
            (
                await session.execute(
                    select(StepTiming)
                    .where(StepTiming.queue_item_id == item.id)
                    .order_by(StepTiming.step)
                )
            )
            .scalars()
            .all()
        )
        assert [t.step for t in timings] == list(PIPELINE_ORDER)
        assert all(t.duration_ms >= 1 and t.paper_id == paper.id for t in timings)
    for name in PIPELINE_ORDER:
        assert [c.step for c in steps[name].calls] == [name]


async def test_park_stops_the_item_and_keeps_step_changes(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)

    async def park_pdf(ctx: StepContext) -> StepResult:
        return StepResult.park("needs_pdf")

    steps = fake_steps(pdf_search=park_pdf)
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.PARKED
    async with db_sm() as session:
        item = await get_item(session, item.id)
        paper = await get_paper(session, paper.id)
        assert item.state is QueueItemState.PARKED
        assert item.finished_at is not None
        assert item.current_step is None
        assert paper.last_completed_step is StepName.PDF_SEARCH
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE, StepName.PDF_SEARCH]


async def test_done_outcome_skips_remaining_steps_and_sets_ready(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)

    steps = fake_steps(explore=lambda ctx: _done())
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.DONE
    async with db_sm() as session:
        paper = await get_paper(session, paper.id)
        assert paper.status is PaperStatus.READY
        assert paper.last_completed_step is StepName.EXPLORE
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == list(PIPELINE_ORDER)  # explore is last anyway


async def test_done_mid_pipeline_skips_the_rest(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await make_item(session, paper)
    steps = fake_steps(resolve=lambda ctx: _done("already resolved"))
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.DONE
    async with db_sm() as session:
        paper = await get_paper(session, paper.id)
        assert paper.last_completed_step is StepName.RESOLVE
        assert paper.status is PaperStatus.READY
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE]


async def test_exception_retries_with_backoff_then_fails_after_max_attempts(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)
    calls: list[StepName] = []

    async def boom(ctx: StepContext) -> StepResult:
        calls.append(StepName.RESOLVE)
        raise RuntimeError("step exploded")

    steps = fake_steps(resolve=boom)
    pipeline = Pipeline(steps, retry_backoff_s=lambda attempt: 60.0)

    async def force_run() -> QueueItemState:
        # Simulate a re-claim (in production the claim is its own committed transaction, so the
        # row lock is free again; inside this test's single outer transaction we set it directly).
        async with db_sm() as session, session.begin():
            fresh = await get_item(session, item.id)
            fresh.state = QueueItemState.RUNNING
            fresh.started_at = datetime.now(UTC)
            fresh.not_before = None
        return await pipeline.run_item(db_sm, item.id)

    result = await claim_and_run(db_sm, pipeline)
    for expected_attempts in range(1, MAX_ATTEMPTS):
        async with db_sm() as session:
            fresh = await get_item(session, item.id)
            assert result is QueueItemState.QUEUED
            assert fresh.state is QueueItemState.QUEUED
            assert fresh.attempts == expected_attempts
            assert fresh.last_error is not None and "step exploded" in fresh.last_error
            assert fresh.not_before is not None
            assert fresh.not_before > datetime.now(UTC)
            assert fresh.current_step is None
        result = await force_run()
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert result is QueueItemState.FAILED
        assert fresh.state is QueueItemState.FAILED
        assert fresh.attempts == MAX_ATTEMPTS
        assert fresh.finished_at is not None
        assert "RuntimeError" in (fresh.last_error or "")
        paper = await get_paper(session, paper.id)
        assert paper.status is PaperStatus.FAILED
    assert len(calls) == MAX_ATTEMPTS


async def test_source_unavailable_defers_without_consuming_an_attempt(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)

    async def unavailable(ctx: StepContext) -> StepResult:
        raise SourceUnavailable(SourceName.S2, retry_after_s=120.0)

    steps = fake_steps(resolve=unavailable)
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.attempts == 0  # defer does not consume an attempt
        assert fresh.not_before is not None
        delta = fresh.not_before - datetime.now(UTC)
        assert timedelta(seconds=100) < delta <= timedelta(seconds=121)
        assert fresh.last_error is not None and "s2" in fresh.last_error


@pytest.mark.parametrize(
    "error",
    [GrobidUnavailable(120.0, "grobid busy"), LlmUnavailable(120.0, "llm rate limited")],
    ids=["grobid", "llm"],
)
async def test_any_service_unavailable_defers_without_consuming_an_attempt(
    db_sm: async_sessionmaker[AsyncSession], error: ServiceUnavailable
) -> None:
    # Sprint 2: GROBID and the LLM provider go through the same defer path as sources.
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)

    async def unavailable(ctx: StepContext) -> StepResult:
        raise error

    pipeline = Pipeline(fake_steps(resolve=unavailable))
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.attempts == 0
        assert fresh.not_before is not None
        assert fresh.not_before - datetime.now(UTC) > timedelta(seconds=100)
        assert fresh.last_error == str(error)


async def test_step_result_defer_is_honoured(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)
    steps = fake_steps(parse=lambda ctx: StepResult.defer(5.0, "waiting"))
    pipeline = Pipeline(steps)
    await claim_and_run(db_sm, pipeline)
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.attempts == 0
        assert fresh.last_error == "waiting"
        assert fresh.not_before is not None


async def test_resume_from_last_completed_step_after_crash(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The paper completed ``resolve`` and ``pdf_search`` before the worker died: the item
    resumes at ``parse`` (crash recovery, design §6.7)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session, last_completed_step=StepName.PDF_SEARCH)
        await make_item(session, paper)
    steps = fake_steps()
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.DONE
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.PARSE, StepName.ANALYZE, StepName.EXPLORE]
    async with db_sm() as session:
        assert (await get_paper(session, paper.id)).last_completed_step is StepName.EXPLORE


async def test_resume_after_pdf_starts_at_parse(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session, last_completed_step=StepName.PDF_SEARCH)
        await make_item(
            session, paper, kind=QueueItemKind.RESUME_AFTER_PDF, start_step=StepName.PARSE
        )
    steps = fake_steps()
    pipeline = Pipeline(steps)
    await claim_and_run(db_sm, pipeline)
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.PARSE, StepName.ANALYZE, StepName.EXPLORE]


async def test_steps_subset_runs_only_those_steps(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A ready paper re-enqueued for reprocessing (new item via the real Enqueuer, so its
    ``last_completed_step`` is reset) with ``steps=[explore]`` re-runs only ``explore``."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(
            session, status=PaperStatus.READY, last_completed_step=StepName.EXPLORE
        )
        paper_id = paper.id
    async with db_sm() as session, session.begin():
        await PgEnqueuer(session)(
            paper_id=paper_id,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            depth=0,
            exploration_run_id=None,
            enqueued_by=None,
            start_step=StepName.EXPLORE,
            steps=[StepName.EXPLORE],
        )
    async with db_sm() as session:
        assert (await get_paper(session, paper_id)).last_completed_step is None
    steps = fake_steps()
    pipeline = Pipeline(steps)
    result = await claim_and_run(db_sm, pipeline)
    assert result is QueueItemState.DONE
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.EXPLORE]


async def test_pause_requeues_after_the_current_step(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """``should_continue`` False between steps: the item goes back to queued and the
    remaining steps do not run."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)
    steps = fake_steps()
    pipeline = Pipeline(steps)
    calls = {"n": 0}

    async def should_continue() -> bool:
        calls["n"] += 1
        return calls["n"] == 1  # allow the first step, stop before the second

    result = await claim_and_run(db_sm, pipeline, should_continue=should_continue)
    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.current_step is None
        assert fresh.not_before is None
        assert fresh.attempts == 0
        assert (await get_paper(session, paper.id)).last_completed_step is StepName.RESOLVE
    ran = [c.step for step in steps.values() for c in step.calls]
    assert ran == [StepName.RESOLVE]


async def test_run_item_on_non_running_item_is_a_noop(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper, state=QueueItemState.CANCELLED)
    steps = fake_steps()
    pipeline = Pipeline(steps)
    result = await pipeline.run_item(db_sm, item.id)
    assert result is QueueItemState.CANCELLED
    assert all(not step.calls for step in steps.values())


async def test_step_can_enqueue_other_papers(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The explore step uses ``ctx.enqueue`` (the real PgEnqueuer) to queue references."""
    async with db_sm() as session, session.begin():
        seed = await make_paper(session, title="seed")
        await make_item(session, seed)
        ref = await make_paper(session, title="reference")

    async def explore(ctx: StepContext) -> StepResult:
        await ctx.enqueue(
            paper_id=ref.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=ctx.depth + 1,
            exploration_run_id=ctx.exploration_run_id,
            enqueued_by=None,
        )
        return StepResult.proceed()

    steps = fake_steps(explore=explore)
    pipeline = Pipeline(steps)
    await claim_and_run(db_sm, pipeline)
    async with db_sm() as session:
        ref_item = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == ref.id))
        ).scalar_one()
        assert ref_item.state is QueueItemState.QUEUED
        assert ref_item.priority == 40
        assert ref_item.depth == 1


async def test_step_names_for_combines_start_step_progress_and_subset() -> None:
    pipeline = Pipeline(fake_steps())
    paper = Paper(title="p")
    # subset only
    item = QueueItem(paper_id=paper.id, kind=QueueItemKind.REPROCESS, steps=[StepName.EXPLORE])
    assert pipeline.step_names_for(item, paper) == [StepName.EXPLORE]
    # start_step + progress: resume_after_pdf after a crash at pdf_search
    paper2 = Paper(title="p2", last_completed_step=StepName.PDF_SEARCH)
    item2 = QueueItem(
        paper_id=paper2.id, kind=QueueItemKind.RESUME_AFTER_PDF, start_step=StepName.PARSE
    )
    assert pipeline.step_names_for(item2, paper2) == [
        StepName.PARSE,
        StepName.ANALYZE,
        StepName.EXPLORE,
    ]
    # progress alone: crash after analyze resumes at explore
    paper3 = Paper(title="p3", last_completed_step=StepName.ANALYZE)
    item3 = QueueItem(paper_id=paper3.id, kind=QueueItemKind.PROCESS)
    assert pipeline.step_names_for(item3, paper3) == [StepName.EXPLORE]


async def _done(reason: str | None = None) -> StepResult:
    return StepResult.done(reason)


async def test_drop_while_running_aborts_the_runner(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A running item cancelled mid-run: the runner notices at the next step boundary and
    does not run further steps or overwrite the cancelled state."""
    from paperz.queue import service

    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(
            session, paper, state=QueueItemState.RUNNING, heartbeat_at=datetime.now(UTC)
        )
        item_id = item.id
    steps = fake_steps()
    pipeline = Pipeline(steps)
    async with db_sm() as session, session.begin():
        await service.drop(session, item_id)
    result = await pipeline.run_item(db_sm, item_id)
    assert result is QueueItemState.CANCELLED
    assert all(not step.calls for step in steps.values())
    async with db_sm() as session:
        assert (await get_item(session, item_id)).state is QueueItemState.CANCELLED


def test_pipeline_requires_every_step() -> None:
    with pytest.raises(ValueError, match="missing steps"):
        Pipeline({StepName.RESOLVE: NoopStep(StepName.RESOLVE)})
