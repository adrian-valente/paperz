"""Tests for the queue service (``paperz.queue.service``) used by T8b's API routes:
``get_overview`` (running item, counts, next items with positions, ETA, paused sources),
``pause``/``resume``, ``bump``, ``drop``, ``retry`` and the exploration-run controls."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemState,
    SourceName,
)
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Author, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, QueueState, StepTiming
from paperz.queue import service
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import get_item, make_item, make_paper

pytestmark = pytest.mark.db


async def test_get_overview_empty_queue(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        overview = await service.get_overview(session)
    assert overview.paused is False
    assert overview.concurrency == 1
    assert overview.running is None
    assert overview.counts.by_state == {}
    assert overview.counts.by_depth == {}
    assert overview.next_items == []
    assert overview.eta_seconds == 0.0
    assert overview.paused_sources == []


async def test_get_overview_shapes_running_counts_next_and_positions(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        seed = await make_paper(session, title="seed", is_seed=True)
        running_paper = await make_paper(session, title="running", status=PaperStatus.PDF_SEARCH)
        q1 = await make_paper(session, title="q1")
        author = Author(name="Alice")
        session.add(author)
        await session.flush()
        session.add(PaperAuthor(paper_id=q1.id, author_id=author.id, position=0))
        q2 = await make_paper(session, title="q2")
        q3 = await make_paper(session, title="q3")
        parked_p = await make_paper(session, title="parked", status=PaperStatus.NEEDS_PDF)
        failed_p = await make_paper(session, title="failed", status=PaperStatus.FAILED)
        done_p = await make_paper(session, title="done", status=PaperStatus.READY)
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2)
        session.add(run)
        await session.flush()
        running = await make_item(
            session,
            running_paper,
            state=QueueItemState.RUNNING,
            priority=40,
            depth=2,
            current_step=StepName.PDF_SEARCH,
            heartbeat_at=datetime.now(UTC),
            exploration_run_id=run.id,
        )
        await make_item(
            session,
            q1,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
        )
        await make_item(
            session,
            q2,
            priority=30,
            depth=2,
            exploration_run_id=run.id,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 2, tzinfo=UTC),
        )
        await make_item(
            session,
            q3,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            enqueued_at=datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC),
        )
        await make_item(session, parked_p, state=QueueItemState.PARKED, priority=40, depth=1)
        await make_item(
            session,
            failed_p,
            state=QueueItemState.FAILED,
            priority=40,
            depth=1,
            last_error="boom",
            attempts=3,
        )
        await make_item(session, done_p, state=QueueItemState.DONE, priority=40, depth=0)
        overview = await service.get_overview(session)

    assert overview.paused is False
    assert overview.running is not None
    assert overview.running.id == running.id
    assert overview.running.state is QueueItemState.RUNNING
    assert overview.running.current_step == "pdf_search"
    assert overview.running.paper.title == "running"
    assert overview.running.position is None
    # by_state counts items in every state; by_depth counts non-terminal items only
    assert overview.counts.by_state == {
        QueueItemState.RUNNING: 1,
        QueueItemState.QUEUED: 3,
        QueueItemState.PARKED: 1,
        QueueItemState.FAILED: 1,
        QueueItemState.DONE: 1,
    }
    assert overview.counts.by_depth == {1: 3, 2: 2}
    # next items: claimable queued in claim order with 1-based positions, then parked, then
    # failed (T8b's overview change: the queue view shows those in the same table for
    # resume/retry) — with no position.
    assert [i.paper.title for i in overview.next_items] == [
        "q1",
        "q3",
        "q2",
        "parked",
        "failed",
    ]
    assert [i.position for i in overview.next_items] == [1, 2, 3, None, None]
    assert [i.state for i in overview.next_items] == [
        QueueItemState.QUEUED,
        QueueItemState.QUEUED,
        QueueItemState.QUEUED,
        QueueItemState.PARKED,
        QueueItemState.FAILED,
    ]
    assert overview.next_items[0].paper.authors[0].name == "Alice"
    assert overview.next_items[0].exploration_run_id == run.id
    assert overview.next_items[-1].last_error == "boom"


async def test_get_overview_next_items_skip_paused_runs(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        seed = await make_paper(session)
        p_active = await make_paper(session, title="active")
        p_paused = await make_paper(session, title="paused-run-item")
        run_a = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
        run_p = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.PAUSED)
        session.add_all([run_a, run_p])
        await session.flush()
        await make_item(session, p_active, priority=10, exploration_run_id=run_a.id)
        await make_item(session, p_paused, priority=100, exploration_run_id=run_p.id)
        overview = await service.get_overview(session)
    assert [i.paper.title for i in overview.next_items] == ["active"]


async def test_eta_fallback_without_timings(db_sm: async_sessionmaker[AsyncSession]) -> None:
    """No step_timings yet: 60 s per paper with a PDF, 3 s without (design §6.7)."""
    async with db_sm() as session, session.begin():
        p_pdf = await make_paper(session, pdf_status=PdfStatus.FOUND)
        p_no = await make_paper(session, pdf_status=PdfStatus.NOT_FOUND)
        p_unknown = await make_paper(session)
        await make_item(session, p_pdf)
        await make_item(session, p_no)
        await make_item(session, p_unknown)
        eta = await service.compute_eta_seconds(session)
    assert eta == 60.0 + 3.0 + 3.0


async def test_eta_uses_median_timings_weighted_by_needs_pdf_rate(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        # 4 papers with timings: 1 needs_pdf (2 s), 3 processed (10 s, 20 s, 30 s)
        papers = []
        for i, (status, ms) in enumerate(
            [
                (PaperStatus.NEEDS_PDF, 2000),
                (PaperStatus.READY, 10000),
                (PaperStatus.READY, 20000),
                (PaperStatus.READY, 30000),
            ]
        ):
            p = await make_paper(session, title=f"hist{i}", status=status)
            session.add(StepTiming(paper_id=p.id, step=StepName.RESOLVE, duration_ms=ms))
            papers.append(p)
        # 2 pending items
        q1 = await make_paper(session, title="pending1")
        q2 = await make_paper(session, title="pending2")
        await make_item(session, q1)
        await make_item(session, q2)
        eta = await service.compute_eta_seconds(session)
    # rate = 1/4, med_needs_pdf = 2000 ms, med_other = 20000 ms
    per_paper_ms = 0.25 * 2000 + 0.75 * 20000
    assert eta == pytest.approx(2 * per_paper_ms / 1000.0)


async def test_eta_zero_when_nothing_queued(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        p = await make_paper(session)
        await make_item(session, p, state=QueueItemState.DONE)
        assert await service.compute_eta_seconds(session) == 0.0


async def test_paused_sources_come_from_the_circuit_breaker_repo(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """``get_overview`` lists open circuit breakers via the ``CircuitBreakerRepo`` (T3b's
    Postgres impl stores them in ``source_breakers``); expired ones are not listed."""
    from paperz.contracts.fakes import InMemoryCircuitBreakerRepo

    breaker = InMemoryCircuitBreakerRepo()
    until = datetime.now(UTC) + timedelta(minutes=10)
    await breaker.trip(SourceName.S2, until)
    await breaker.trip(SourceName.ARXIV, datetime.now(UTC) - timedelta(minutes=1))  # expired
    async with db_sm() as session, session.begin():
        overview = await service.get_overview(session, breaker=breaker)
    assert len(overview.paused_sources) == 1
    assert overview.paused_sources[0].source is SourceName.S2
    assert overview.paused_sources[0].until == until
    # without a breaker wired, no pauses are reported
    async with db_sm() as session, session.begin():
        overview = await service.get_overview(session)
    assert overview.paused_sources == []


async def test_pause_and_resume(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        qs = await service.pause(session, reason="maintenance")
        assert qs.paused is True
        assert qs.paused_reason == "maintenance"
    async with db_sm() as session:
        qs = (await session.execute(select(QueueState))).scalar_one()
        assert qs.paused is True
    async with db_sm() as session, session.begin():
        qs = await service.resume(session)
        assert qs.paused is False
        assert qs.paused_reason is None
    async with db_sm() as session:
        qs = (await session.execute(select(QueueState))).scalar_one()
        assert qs.paused is False


async def test_bump_moves_item_to_the_top(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        p1 = await make_paper(session, title="a")
        p2 = await make_paper(session, title="b")
        i1 = await make_item(session, p1, priority=10)
        await make_item(session, p2, priority=50)
        bumped = await service.bump(session, i1.id)
        assert bumped.priority == 51
        overview = await service.get_overview(session)
    assert [i.paper.title for i in overview.next_items] == ["a", "b"]


async def test_bump_unknown_item_and_terminal_item(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    import uuid

    async with db_sm() as session, session.begin():
        p = await make_paper(session)
        done = await make_item(session, p, state=QueueItemState.DONE)
        with pytest.raises(LookupError):
            await service.bump(session, uuid.uuid4())
        with pytest.raises(ValueError, match="done"):
            await service.bump(session, done.id)


async def test_drop_cancels_queued_item(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        p = await make_paper(session)
        item = await make_item(session, p)
        dropped = await service.drop(session, item.id)
        assert dropped.state is QueueItemState.CANCELLED
        assert dropped.finished_at is not None
        assert dropped.current_step is None
    async with db_sm() as session:
        assert (await get_item(session, item.id)).state is QueueItemState.CANCELLED


async def test_drop_terminal_or_unknown_item_raises(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    import uuid

    async with db_sm() as session, session.begin():
        p = await make_paper(session)
        done = await make_item(session, p, state=QueueItemState.DONE)
        with pytest.raises(LookupError):
            await service.drop(session, uuid.uuid4())
        with pytest.raises(ValueError, match="done"):
            await service.drop(session, done.id)


async def test_retry_requeues_failed_item_at_original_priority(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        p = await make_paper(session)
        item = await make_item(
            session, p, state=QueueItemState.FAILED, priority=42, attempts=3, last_error="boom"
        )
        retried = await service.retry(session, item.id)
        assert retried.state is QueueItemState.QUEUED
        assert retried.attempts == 0
        assert retried.last_error is None
        assert retried.priority == 42
        assert retried.finished_at is None
        assert retried.not_before is None
        # only failed items can be retried
        with pytest.raises(ValueError, match="failed"):
            await service.retry(session, item.id)


@pytest.mark.parametrize(
    ("run_state", "expected_run_state", "keeps_run"),
    [
        (ExplorationRunState.DONE, ExplorationRunState.ACTIVE, True),
        (ExplorationRunState.CANCELLED, ExplorationRunState.CANCELLED, False),
        (ExplorationRunState.PAUSED, ExplorationRunState.PAUSED, True),
        (ExplorationRunState.ACTIVE, ExplorationRunState.ACTIVE, True),
    ],
)
async def test_retry_makes_item_of_finished_run_claimable(
    db_sm: async_sessionmaker[AsyncSession],
    run_state: ExplorationRunState,
    expected_run_state: ExplorationRunState,
    keeps_run: bool,
) -> None:
    # Regression: retrying a failed item whose run was already ``done`` left it queued forever,
    # since the dispatcher only claims items of active runs.
    async with db_sm() as session, session.begin():
        seed = await make_paper(session, is_seed=True)
        p = await make_paper(session, status=PaperStatus.FAILED)
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=1, state=run_state)
        session.add(run)
        await session.flush()
        item = await make_item(
            session, p, state=QueueItemState.FAILED, exploration_run_id=run.id, last_error="x"
        )
        retried = await service.retry(session, item.id)
        await session.refresh(run)
        assert run.state is expected_run_state
        assert retried.exploration_run_id == (run.id if keeps_run else None)
        claimable = run_state is not ExplorationRunState.PAUSED
        claimed = (
            await session.execute(
                select(QueueItem.id).where(
                    QueueItem.id == item.id,
                    QueueItem.state == QueueItemState.QUEUED,
                    (QueueItem.exploration_run_id.is_(None))
                    | QueueItem.exploration_run_id.in_(
                        select(ExplorationRun.id).where(
                            ExplorationRun.state == ExplorationRunState.ACTIVE
                        )
                    ),
                )
            )
        ).scalar_one_or_none()
        assert (claimed is not None) is claimable


async def test_cancel_run_cancels_pending_items_and_sets_state(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        seed = await make_paper(session, is_seed=True)
        p1 = await make_paper(session, title="r1")
        p2 = await make_paper(session, title="r2")
        run = ExplorationRun(
            seed_paper_id=seed.id, max_depth=2, counts={"discovered": 5, "queued": 2}
        )
        session.add(run)
        await session.flush()
        i1 = await make_item(session, p1, exploration_run_id=run.id, priority=40)
        i2 = await make_item(
            session, p2, state=QueueItemState.PARKED, exploration_run_id=run.id, priority=40
        )
        cancelled = await service.cancel_run(session, run.id)
        assert cancelled.state is ExplorationRunState.CANCELLED
        assert (await get_item(session, i1.id)).state is QueueItemState.CANCELLED
        assert (await get_item(session, i2.id)).state is QueueItemState.CANCELLED
        # idempotent
        again = await service.cancel_run(session, run.id)
        assert again.state is ExplorationRunState.CANCELLED


async def test_pause_and_resume_run(db_sm: async_sessionmaker[AsyncSession]) -> None:
    async with db_sm() as session, session.begin():
        seed = await make_paper(session)
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2)
        session.add(run)
        await session.flush()
        paused = await service.pause_run(session, run.id)
        assert paused.state is ExplorationRunState.PAUSED
        resumed = await service.resume_run(session, run.id)
        assert resumed.state is ExplorationRunState.ACTIVE


async def test_run_controls_unknown_ids_raise(db_sm: async_sessionmaker[AsyncSession]) -> None:
    import uuid

    async with db_sm() as session, session.begin():
        with pytest.raises(LookupError):
            await service.pause_run(session, uuid.uuid4())
        with pytest.raises(LookupError):
            await service.resume_run(session, uuid.uuid4())
        with pytest.raises(LookupError):
            await service.cancel_run(session, uuid.uuid4())


async def test_eta_single_group_uses_that_groups_median(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """All timed papers ended in needs_pdf: the ETA uses that group's median alone."""
    async with db_sm() as session, session.begin():
        hist = await make_paper(session, title="h", status=PaperStatus.NEEDS_PDF)
        session.add(StepTiming(paper_id=hist.id, step=StepName.RESOLVE, duration_ms=4000))
        q = await make_paper(session, title="q")
        await make_item(session, q)
        eta = await service.compute_eta_seconds(session)
    assert eta == pytest.approx(4.0)
