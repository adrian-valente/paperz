"""Unit tests for the ``explore`` step and exploration-run counts (T7).

The step runs against the rolled-back ``db_session`` with the recording fakes from
``contracts.fakes`` as ``ctx.enqueue`` / ``ctx.publish``. No live network.
"""

import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
    SettingKey,
    SourceName,
)
from paperz.contracts.events import ExplorationRunChanged
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import Priority, StepContext, StepName
from paperz.contracts.sources import Identifier, IdKind, SourcePaper, SourceUnavailable
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline.run_counts import compute_run_counts, refresh_run
from paperz.pipeline.steps.explore import ExploreStep, exploration_max_depth

pytestmark = pytest.mark.db


def make_ctx(
    session: AsyncSession,
    paper_id: uuid.UUID,
    *,
    depth: int = 0,
    run_id: uuid.UUID | None = None,
    enqueuer: RecordingEnqueuer | None = None,
    publisher: RecordingPublisher | None = None,
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=run_id,
        session=session,
        enqueue=enqueuer or RecordingEnqueuer(),
        publish=publisher or RecordingPublisher(),
    )


async def add_paper(session: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(**kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def add_run(session: AsyncSession, seed: Paper) -> ExplorationRun:
    run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
    session.add(run)
    await session.flush()
    session.add(
        QueueItem(
            paper_id=seed.id,
            kind=QueueItemKind.PROCESS,
            priority=100,
            depth=0,
            exploration_run_id=run.id,
            state=QueueItemState.QUEUED,
        )
    )
    await session.flush()
    return run


async def test_explore_enqueues_resolved_citations_one_depth_further(
    db_session: AsyncSession,
) -> None:
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7x-seed", min_depth=0, status=PaperStatus.EXPLORING
    )
    run = await add_run(db_session, seed)
    cited = [
        await add_paper(
            db_session,
            title=f"ref {i}",
            doi=f"10.5555/t7x-r{i}",
            min_depth=7,
            status=PaperStatus.QUEUED,
        )
        for i in range(3)
    ]
    for c in cited:
        db_session.add(Citation(citing_id=seed.id, cited_id=c.id, sources=["s2"]))
    # An unresolved reference must not be enqueued.
    db_session.add(Citation(citing_id=seed.id, cited_id=None, raw_reference="raw ref"))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()
    publisher = RecordingPublisher()

    result = await ExploreStep().run(
        make_ctx(db_session, seed.id, run_id=run.id, enqueuer=enqueuer, publisher=publisher)
    )

    assert result.outcome == "continue"
    assert len(enqueuer.items) == 3
    for c in cited:
        call = enqueuer.items[c.id]
        assert call.kind == QueueItemKind.PROCESS
        assert call.priority == Priority.exploration(1) == 40
        assert call.depth == 1
        assert call.exploration_run_id == run.id
        assert call.enqueued_by is None
        assert call.start_step is None
        row = (await db_session.execute(select(Paper).where(Paper.id == c.id))).scalar_one()
        assert row.min_depth == 1  # lowered from 7
    events = [e for e in publisher.events if isinstance(e, ExplorationRunChanged)]
    assert len(events) == 1 and events[0].run_id == run.id


async def test_explore_does_not_expand_at_max_depth(db_session: AsyncSession) -> None:
    # This test needs max depth 2 (it checks a depth-2 paper is not expanded); set it explicitly
    # — the seeded default is 1 since C1 (migration 0006).
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
    )
    seed = await add_paper(
        db_session, title="deep", doi="10.5555/t7x-deep", min_depth=2, status=PaperStatus.EXPLORING
    )
    run = await add_run(db_session, seed)
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/t7x-deepr", min_depth=3, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()
    publisher = RecordingPublisher()

    result = await ExploreStep().run(
        make_ctx(
            db_session, seed.id, depth=2, run_id=run.id, enqueuer=enqueuer, publisher=publisher
        )
    )

    assert result.outcome == "continue"
    assert enqueuer.items == {}  # min_depth 2 == max_depth 2: processed, not expanded
    # ...but the run counts are still refreshed.
    assert any(isinstance(e, ExplorationRunChanged) for e in publisher.events)


async def test_explore_reenqueues_ready_cited_paper_with_explore_only(
    db_session: AsyncSession,
) -> None:
    # Needs max depth 2: a ready paper whose min_depth drops to 1 must be re-explored only
    # because 1 < max_depth. Set it explicitly — the seeded default is 1 since C1.
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
    )
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7x-s2", min_depth=0, status=PaperStatus.EXPLORING
    )
    await add_run(db_session, seed)
    ready_deep = await add_paper(
        db_session,
        title="ready deep",
        doi="10.5555/t7x-ready",
        min_depth=2,
        status=PaperStatus.READY,
    )
    ready_shallow = await add_paper(
        db_session,
        title="ready shallow",
        doi="10.5555/t7x-ready2",
        min_depth=1,
        status=PaperStatus.READY,
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=ready_deep.id, sources=["s2"]))
    db_session.add(Citation(citing_id=seed.id, cited_id=ready_shallow.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    deep_call = enqueuer.items[ready_deep.id]
    assert deep_call.start_step == StepName.EXPLORE  # min_depth dropped 2 -> 1 < max_depth
    assert deep_call.depth == 1
    # R8: a ``ready`` cited paper whose ``min_depth`` did not drop is not enqueued at all —
    # never as a full ``process`` item (that is what re-processed ready papers endlessly).
    assert ready_shallow.id not in enqueuer.items
    row = (await db_session.execute(select(Paper).where(Paper.id == ready_deep.id))).scalar_one()
    assert row.min_depth == 1


async def test_explore_does_not_enqueue_needs_pdf_or_failed_cited_papers(
    db_session: AsyncSession,
) -> None:
    """design §5/§6.7: a parked ``needs_pdf`` paper re-enters only via ``resume_after_pdf``, a
    ``failed`` paper only via a manual retry — explore must not enqueue either (the T6 enqueuer
    would reactivate the parked row / insert a fresh item), but a shorter path still lowers
    their ``min_depth``."""
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7x-skip", min_depth=0, status=PaperStatus.EXPLORING
    )
    needs_pdf = await add_paper(
        db_session,
        title="paywalled",
        doi="10.5555/t7x-skipnp",
        min_depth=9,
        status=PaperStatus.NEEDS_PDF,
    )
    failed = await add_paper(
        db_session, title="broken", doi="10.5555/t7x-skipf", min_depth=9, status=PaperStatus.FAILED
    )
    ok = await add_paper(
        db_session, title="fine", doi="10.5555/t7x-skipok", min_depth=9, status=PaperStatus.QUEUED
    )
    for cited in (needs_pdf, failed, ok):
        db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    assert set(enqueuer.items) == {ok.id}  # only the processable cited paper is enqueued
    for cited in (needs_pdf, failed):
        row = (await db_session.execute(select(Paper).where(Paper.id == cited.id))).scalar_one()
        assert row.min_depth == 1  # lowered by the shorter path even though not enqueued


async def test_explore_never_expands_needs_pdf_papers(db_session: AsyncSession) -> None:
    seed = await add_paper(
        db_session,
        title="paywalled",
        doi="10.5555/t7x-np",
        min_depth=0,
        status=PaperStatus.NEEDS_PDF,
    )
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/t7x-npr", min_depth=5, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    assert enqueuer.items == {}


async def test_explore_uses_max_depth_from_settings(db_session: AsyncSession) -> None:
    assert await exploration_max_depth(db_session) == 1  # seeded by migration 0006 (C1)
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=3)
    )
    await db_session.flush()
    assert await exploration_max_depth(db_session) == 3
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7x-d3", min_depth=2, status=PaperStatus.EXPLORING
    )
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/t7x-d3r", min_depth=9, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    await ExploreStep().run(make_ctx(db_session, seed.id, depth=2, enqueuer=enqueuer))

    assert enqueuer.items[cited.id].depth == 3  # 2 < max_depth 3 now: expanded
    assert enqueuer.items[cited.id].priority == Priority.exploration(3)


async def test_compute_run_counts_buckets_papers_by_status(db_session: AsyncSession) -> None:
    seed = await add_paper(db_session, title="seed", doi="10.5555/t7c-seed", min_depth=0)
    run = await add_run(db_session, seed)
    papers = {
        "ready": await add_paper(
            db_session, title="r", doi="10.5555/t7c-r", status=PaperStatus.READY
        ),
        "needs_pdf": await add_paper(
            db_session, title="n", doi="10.5555/t7c-n", status=PaperStatus.NEEDS_PDF
        ),
        "failed": await add_paper(
            db_session, title="f", doi="10.5555/t7c-f", status=PaperStatus.FAILED
        ),
        "queued": await add_paper(
            db_session, title="q", doi="10.5555/t7c-q", status=PaperStatus.QUEUED
        ),
    }
    for p in papers.values():
        db_session.add(
            QueueItem(
                paper_id=p.id,
                kind=QueueItemKind.PROCESS,
                priority=40,
                depth=1,
                exploration_run_id=run.id,
                state=QueueItemState.QUEUED,
            )
        )
    # A paper of another run must not be counted.
    other_seed = await add_paper(db_session, title="other", doi="10.5555/t7c-o")
    await add_run(db_session, other_seed)
    await db_session.flush()

    counts = await compute_run_counts(db_session, run.id)

    assert counts == {
        "discovered": 5,  # seed + 4 papers of this run
        "queued": 2,  # seed (queued) + the queued paper
        "ready": 1,
        "needs_pdf": 1,
        "failed": 1,
        "unexplored": 0,
    }


async def test_compute_run_counts_marks_beyond_max_depth_stubs_unexplored(
    db_session: AsyncSession,
) -> None:
    """C1: reference stubs discovered beyond the current max depth have no queue item and will
    not get one at that depth, so they are counted as ``unexplored`` — not ``queued`` — while the
    buckets still partition ``discovered``. The default max depth is 1 (migration 0006)."""
    seed = await add_paper(db_session, title="seed", doi="10.5555/t7c2-seed", min_depth=0)
    run = await add_run(db_session, seed)
    depth1 = await add_paper(
        db_session, title="d1", doi="10.5555/t7c2-d1", min_depth=1, status=PaperStatus.READY
    )
    # A stub discovered from the depth-1 paper (min_depth 2 > max_depth 1): never enqueued.
    await add_paper(
        db_session,
        title="beyond",
        doi="10.5555/t7c2-beyond",
        min_depth=2,
        status=PaperStatus.QUEUED,
        discovered_from=depth1.id,
    )
    # A stub of a still-queued paper (min_depth 1 <= max_depth): will be enqueued when the
    # citing paper explores, so it stays ``queued``.
    pending_citer = await add_paper(
        db_session, title="citer", doi="10.5555/t7c2-citer", min_depth=0, status=PaperStatus.QUEUED
    )
    await add_paper(
        db_session,
        title="pending stub",
        doi="10.5555/t7c2-pending",
        min_depth=1,
        status=PaperStatus.QUEUED,
        discovered_from=pending_citer.id,
    )
    db_session.add(
        QueueItem(
            paper_id=depth1.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            state=QueueItemState.DONE,
        )
    )
    db_session.add(
        QueueItem(
            paper_id=pending_citer.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            state=QueueItemState.QUEUED,
        )
    )
    await db_session.flush()

    counts = await compute_run_counts(db_session, run.id)

    assert counts == {
        "discovered": 5,  # seed + depth-1 + citer + the two stubs
        "queued": 3,  # the seed + the citer + the pending stub (all have items / min_depth 1)
        "ready": 1,
        "needs_pdf": 0,
        "failed": 0,
        "unexplored": 1,  # the beyond-max-depth stub
    }
    assert sum(v for k, v in counts.items() if k != "discovered") == counts["discovered"]

    # Raising the max depth to 2 makes the stub explorable again: it leaves ``unexplored``.
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
    )
    await db_session.flush()
    counts = await compute_run_counts(db_session, run.id)
    assert counts["unexplored"] == 0
    assert counts["queued"] == 4
    assert sum(v for k, v in counts.items() if k != "discovered") == counts["discovered"]


async def test_refresh_run_marks_done_when_no_open_items_and_publishes(
    db_session: AsyncSession,
) -> None:
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7c-done", status=PaperStatus.READY
    )
    run = await add_run(db_session, seed)
    await db_session.execute(
        update(QueueItem)
        .where(QueueItem.exploration_run_id == run.id)
        .values(state=QueueItemState.DONE)
    )
    await db_session.flush()
    publisher = RecordingPublisher()

    refreshed = await refresh_run(db_session, run.id, publisher)

    assert refreshed.state == ExplorationRunState.DONE
    assert refreshed.counts["discovered"] == 1
    assert refreshed.counts["ready"] == 1
    events = [e for e in publisher.events if isinstance(e, ExplorationRunChanged)]
    assert len(events) == 1
    assert events[0].state == ExplorationRunState.DONE
    assert events[0].counts == refreshed.counts


async def test_refresh_run_keeps_open_items_and_paused_runs(
    db_session: AsyncSession,
) -> None:
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7c-open", status=PaperStatus.NEEDS_PDF
    )
    run = await add_run(db_session, seed)
    await db_session.execute(
        update(QueueItem)
        .where(QueueItem.exploration_run_id == run.id)
        .values(state=QueueItemState.PARKED)
    )
    publisher = RecordingPublisher()
    refreshed = await refresh_run(db_session, run.id, publisher)
    assert refreshed.state == ExplorationRunState.ACTIVE  # parked item is still open

    await db_session.execute(
        update(ExplorationRun)
        .where(ExplorationRun.id == run.id)
        .values(state=ExplorationRunState.PAUSED)
    )
    await db_session.execute(
        update(QueueItem)
        .where(QueueItem.exploration_run_id == run.id)
        .values(state=QueueItemState.DONE)
    )
    await db_session.flush()
    refreshed = await refresh_run(db_session, run.id, publisher)
    assert refreshed.state == ExplorationRunState.PAUSED  # not resurrected to done


async def test_refresh_run_unknown_run(db_session: AsyncSession) -> None:
    with pytest.raises(LookupError):
        await refresh_run(db_session, uuid.uuid4(), RecordingPublisher())


# --- B1: prefetch of the cited papers before enqueueing -------------------------------


class _PrefetchS2(FakeSourceClient):
    """An S2 fake that records ``get_papers`` batch calls (the explore prefetch)."""

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__(SourceName.S2)
        self.batch_calls: list[list[Identifier]] = []
        self.fail = fail

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        self.batch_calls.append(list(identifiers))
        if self.fail:
            raise SourceUnavailable(SourceName.S2, retry_after_s=30.0)
        return [None] * len(identifiers)


async def test_explore_prefetches_enqueued_cited_papers_in_one_batch(
    db_session: AsyncSession,
) -> None:
    """B1: before enqueueing, explore batch-prefetches the cited papers that will actually be
    enqueued, so their own resolve steps hit the per-identifier S2 cache."""
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7p-seed", min_depth=0, status=PaperStatus.EXPLORING
    )
    run = await add_run(db_session, seed)
    cited = [
        await add_paper(
            db_session,
            title=f"ref {i}",
            doi=f"10.5555/t7p-r{i}",
            s2_id=f"{i + 1:040x}",
            min_depth=7,
            status=PaperStatus.QUEUED,
        )
        for i in range(3)
    ]
    skipped = await add_paper(
        db_session,
        title="paywalled",
        doi="10.5555/t7p-np",
        min_depth=9,
        status=PaperStatus.NEEDS_PDF,
    )
    for c in [*cited, skipped]:
        db_session.add(Citation(citing_id=seed.id, cited_id=c.id, sources=["s2"]))
    await db_session.flush()
    s2 = _PrefetchS2()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep(clients={SourceName.S2: s2}).run(
        make_ctx(db_session, seed.id, run_id=run.id, enqueuer=enqueuer)
    )

    assert result.outcome == "continue"
    assert len(enqueuer.items) == 3  # the needs_pdf cited paper is not enqueued
    # One prefetch batch with ONE identifier per enqueued paper (the highest-priority one, DOI).
    assert len(s2.batch_calls) == 1
    prefetched = [str(i) for i in s2.batch_calls[0]]
    expected = [str(Identifier(kind=IdKind.DOI, value=c.doi)) for c in cited]
    assert sorted(prefetched) == sorted(expected)
    assert str(Identifier(kind=IdKind.DOI, value=skipped.doi)) not in prefetched


async def test_explore_prefetch_failure_does_not_fail_the_step(db_session: AsyncSession) -> None:
    """B1: a throttled/failed prefetch (``SourceUnavailable``) must not fail explore — the
    children are still enqueued and simply resolve individually later."""
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7pf-seed", min_depth=0, status=PaperStatus.EXPLORING
    )
    run = await add_run(db_session, seed)
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/t7pf-r", min_depth=9, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    s2 = _PrefetchS2(fail=True)
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep(clients={SourceName.S2: s2}).run(
        make_ctx(db_session, seed.id, run_id=run.id, enqueuer=enqueuer)
    )

    assert result.outcome == "continue"
    assert len(s2.batch_calls) == 1  # the prefetch was attempted
    assert set(enqueuer.items) == {cited.id}  # ... and the child was still enqueued


async def test_explore_without_s2_client_does_not_prefetch(db_session: AsyncSession) -> None:
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/t7pn-seed", min_depth=0, status=PaperStatus.EXPLORING
    )
    await add_run(db_session, seed)
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/t7pn-r", min_depth=9, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    assert set(enqueuer.items) == {cited.id}
