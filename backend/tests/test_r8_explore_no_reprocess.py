"""R8: the ``explore`` step must not re-process papers that are already processed.

Live incident 2026-12-05: two seeds at ``min_depth`` 0 citing each other were re-processed in an
endless loop, because ``explore`` enqueued every cited ``ready`` paper with ``start_step=None``
(a full ``process`` — the enqueuer inserts a fresh item and resets ``last_completed_step`` when
the paper has no open item). These tests pin the fix in
:class:`paperz.pipeline.steps.explore.ExploreStep`:

- a cited paper is enqueued as a full ``process`` only when it has not been processed yet
  (a stub, or a paper whose open item is still working through the pipeline);
- a ``ready`` cited paper is enqueued only when its ``min_depth`` dropped below ``max_depth``,
  with ``start_step=EXPLORE`` (expansion only, design §6.6) — otherwise not at all;
- the paper itself is never enqueued (self-citation edges exist in the data);
- the B1 prefetch covers only the papers actually enqueued.

No live network: the explore step runs without source clients (no prefetch) or with a recording
fake, and the pipeline runner/dispatcher run against the rolled-back test database.
"""

import uuid
from collections import Counter
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
    SettingKey,
    SourceName,
)
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import PIPELINE_ORDER, Priority, Step, StepContext, StepName
from paperz.contracts.sources import Identifier, SourcePaper
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.pipeline.base import Pipeline
from paperz.pipeline.steps.explore import ExploreStep
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import FakeStep
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import get_paper, make_item, make_paper

pytestmark = pytest.mark.db

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.05,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


# --- unit tests: the enqueue decision per cited paper (RecordingEnqueuer) ------------------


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


async def add_paper(session: AsyncSession, **kwargs: Any) -> Paper:
    paper = Paper(**kwargs)
    session.add(paper)
    await session.flush()
    return paper


def cite(session: AsyncSession, citing_id: uuid.UUID, cited_id: uuid.UUID) -> None:
    session.add(Citation(citing_id=citing_id, cited_id=cited_id, sources=["s2"]))


class _RecordingS2(FakeSourceClient):
    """An S2 fake that records the ``get_papers`` batch calls (the explore prefetch)."""

    def __init__(self) -> None:
        super().__init__(SourceName.S2)
        self.batch_calls: list[list[Identifier]] = []

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        self.batch_calls.append(list(identifiers))
        return [None] * len(identifiers)


async def test_r8_ready_cited_paper_with_unchanged_min_depth_is_not_enqueued(
    db_session: AsyncSession,
) -> None:
    """A ``ready`` cited paper is not enqueued unless its ``min_depth`` drops below
    ``max_depth`` — never as a full ``process`` item (that is what re-processed ``ready``
    papers endlessly in the 2026-12-05 incident). Its ``min_depth`` is still lowered when the
    path is shorter, and only actually-enqueued papers are prefetched."""
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/r8-u-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    ready_shallow = await add_paper(
        db_session,
        title="ready shallow",
        doi="10.5555/r8-u-r1",
        min_depth=1,
        status=PaperStatus.READY,
    )
    ready_deep = await add_paper(
        db_session,
        title="ready deep",
        doi="10.5555/r8-u-r2",
        min_depth=5,
        status=PaperStatus.READY,
    )
    cite(db_session, seed.id, ready_shallow.id)
    cite(db_session, seed.id, ready_deep.id)
    await db_session.flush()
    s2 = _RecordingS2()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep(clients={SourceName.S2: s2}).run(
        make_ctx(db_session, seed.id, enqueuer=enqueuer)
    )

    assert result.outcome == "continue"
    # Default max_depth is 1, new_depth is 1: min_depth 1 does not drop; min_depth 5 drops to 1
    # but 1 < max_depth 1 is false — neither ready paper is enqueued.
    assert ready_shallow.id not in enqueuer.items
    assert ready_deep.id not in enqueuer.items
    row = (await db_session.execute(select(Paper).where(Paper.id == ready_deep.id))).scalar_one()
    assert row.min_depth == 1  # the shorter path is still recorded
    row = (await db_session.execute(select(Paper).where(Paper.id == ready_shallow.id))).scalar_one()
    assert row.min_depth == 1  # unchanged
    assert s2.batch_calls == []  # nothing was enqueued, so nothing was prefetched


async def test_r8_ready_cited_paper_whose_min_depth_drops_below_max_depth_is_re_explored_only(
    db_session: AsyncSession,
) -> None:
    """design §6.6: a ``ready`` cited paper whose ``min_depth`` drops below ``max_depth`` gets
    ``start_step=EXPLORE`` — expansion only, never a full ``process``."""
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
    )
    await db_session.flush()
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/r8-d-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    ready_deep = await add_paper(
        db_session,
        title="ready deep",
        doi="10.5555/r8-d-r2",
        min_depth=2,
        status=PaperStatus.READY,
    )
    ready_shallow = await add_paper(
        db_session,
        title="ready shallow",
        doi="10.5555/r8-d-r1",
        min_depth=1,
        status=PaperStatus.READY,
    )
    cite(db_session, seed.id, ready_deep.id)
    cite(db_session, seed.id, ready_shallow.id)
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    call = enqueuer.items[ready_deep.id]
    assert call.start_step == StepName.EXPLORE  # min_depth dropped 2 -> 1 < max_depth 2
    assert call.kind == QueueItemKind.PROCESS
    assert call.depth == 1
    assert call.priority == Priority.exploration(1)
    assert ready_shallow.id not in enqueuer.items  # 1 is not < new_depth 1: no drop, no enqueue
    row = (await db_session.execute(select(Paper).where(Paper.id == ready_deep.id))).scalar_one()
    assert row.min_depth == 1


async def test_r8_unprocessed_cited_papers_are_still_enqueued_as_full_process(
    db_session: AsyncSession,
) -> None:
    """Stubs (``queued``, no item yet) and in-progress papers (an open item the enqueuer then
    only updates) are still enqueued as full ``process`` items, exactly as before R8."""
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/r8-s-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    stub = await add_paper(
        db_session, title="stub", doi="10.5555/r8-s-stub", min_depth=9, status=PaperStatus.QUEUED
    )
    in_progress = await add_paper(
        db_session,
        title="analyzing",
        doi="10.5555/r8-s-an",
        min_depth=9,
        status=PaperStatus.ANALYZING,
    )
    cite(db_session, seed.id, stub.id)
    cite(db_session, seed.id, in_progress.id)
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    assert set(enqueuer.items) == {stub.id, in_progress.id}
    for paper_id in (stub.id, in_progress.id):
        call = enqueuer.items[paper_id]
        assert call.kind == QueueItemKind.PROCESS
        assert call.start_step is None  # full process, as before
        assert call.depth == 1
        assert call.priority == Priority.exploration(1)
        row = (await db_session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()
        assert row.min_depth == 1  # lowered from 9


async def test_r8_self_citation_is_never_enqueued(db_session: AsyncSession) -> None:
    """Self-citation edges exist in the data (S2 errors): the paper itself is never enqueued,
    no matter its status."""
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/r8-self-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    stub = await add_paper(
        db_session, title="stub", doi="10.5555/r8-self-stub", min_depth=9, status=PaperStatus.QUEUED
    )
    cite(db_session, seed.id, seed.id)  # self-citation
    cite(db_session, seed.id, stub.id)
    await db_session.flush()
    enqueuer = RecordingEnqueuer()

    result = await ExploreStep().run(make_ctx(db_session, seed.id, enqueuer=enqueuer))

    assert result.outcome == "continue"
    assert set(enqueuer.items) == {stub.id}  # the seed itself is not enqueued
    row = (await db_session.execute(select(Paper).where(Paper.id == seed.id))).scalar_one()
    assert row.min_depth == 0  # a self-edge must not lower the paper's own min_depth either


# --- integration tests: the real dispatcher + runner against the rolled-back database --------


def _pipeline_with_real_explore() -> Pipeline:
    steps: dict[StepName, Step] = {name: FakeStep(name) for name in PIPELINE_ORDER}
    steps[StepName.EXPLORE] = ExploreStep()  # the step under test (no clients: no prefetch)
    return Pipeline(steps)


async def _drain(dispatcher: Dispatcher, *, max_claims: int = 10) -> int:
    """Claim and run items until the queue is empty; returns how many items were claimed."""
    claimed = 0
    while await dispatcher.run_once():
        claimed += 1
        assert claimed <= max_claims, "exploration did not terminate (loop)"
    return claimed


async def _timings_by_paper(
    db_sm: async_sessionmaker[AsyncSession],
) -> dict[uuid.UUID, Counter[StepName]]:
    async with db_sm() as session:
        rows = (await session.execute(select(StepTiming.paper_id, StepTiming.step))).all()
    out: dict[uuid.UUID, Counter[StepName]] = {}
    for paper_id, step in rows:
        if paper_id is None:  # step_timings.paper_id is ON DELETE SET NULL
            continue
        out.setdefault(paper_id, Counter())[StepName(step)] += 1
    return out


async def test_r8_two_seeds_citing_each_other_terminate_without_reprocessing(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The 2026-12-05 incident replayed through the real dispatcher and runner: two seeds at
    ``min_depth`` 0 citing each other (plus a self-citation edge) and one stub. The queue must
    drain with a bounded number of items and no paper processed twice."""
    dispatcher = Dispatcher(db_sm, _pipeline_with_real_explore(), NO_BACKOFF)

    async with db_sm() as session, session.begin():
        seed_a = await make_paper(
            session,
            title="seed A",
            doi="10.5555/r8-a",
            min_depth=0,
            status=PaperStatus.QUEUED,
            is_seed=True,
        )
        seed_b = await make_paper(
            session,
            title="seed B",
            doi="10.5555/r8-b",
            min_depth=0,
            status=PaperStatus.QUEUED,
            is_seed=True,
        )
        stub = await make_paper(
            session, title="stub", doi="10.5555/r8-stub", min_depth=9, status=PaperStatus.QUEUED
        )
        run = ExplorationRun(seed_paper_id=seed_a.id, max_depth=1, state=ExplorationRunState.ACTIVE)
        session.add(run)
        await session.flush()
        await make_item(
            session, seed_a, priority=Priority.USER_ADDED, depth=0, exploration_run_id=run.id
        )
        await make_item(
            session, seed_b, priority=Priority.USER_ADDED, depth=0, exploration_run_id=run.id
        )
        for citing, cited in (
            (seed_a, seed_b),
            (seed_b, seed_a),
            (seed_a, seed_a),  # self-citation edge
            (seed_a, stub),
        ):
            cite(session, citing.id, cited.id)
        paper_ids = [seed_a.id, seed_b.id, stub.id]

    claimed = await _drain(dispatcher)

    assert claimed == 3  # the two seed items and the stub — nothing else was ever enqueued
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
        assert len(items) == 3  # bounded: no fresh item for an already-processed paper
        assert all(item.state is QueueItemState.DONE for item in items)
        for paper_id in paper_ids:
            assert (await get_paper(session, paper_id)).status is PaperStatus.READY
        assert (await get_paper(session, stub.id)).min_depth == 1
        assert (await get_paper(session, seed_a.id)).min_depth == 0
        assert (await get_paper(session, seed_b.id)).min_depth == 0
    timings = await _timings_by_paper(db_sm)
    for paper_id in paper_ids:
        assert timings[paper_id] == Counter({name: 1 for name in PIPELINE_ORDER}), (
            f"paper {paper_id} was processed more than once"
        )


async def test_r8_reprocess_of_a_seed_re_explores_without_reprocessing_its_ready_references(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The UI re-add/reprocess of a seed (``POST /papers`` re-add): the seed itself is
    re-processed (a fresh item resets ``last_completed_step``), but its already-``ready``
    references must not be re-enqueued — only its expansion re-runs."""
    dispatcher = Dispatcher(db_sm, _pipeline_with_real_explore(), NO_BACKOFF)

    async with db_sm() as session, session.begin():
        seed = await make_paper(
            session,
            title="seed",
            doi="10.5555/r8-rp-seed",
            min_depth=0,
            status=PaperStatus.READY,
            is_seed=True,
            last_completed_step=StepName.EXPLORE,
        )
        ref = await make_paper(
            session,
            title="ready ref",
            doi="10.5555/r8-rp-ref",
            min_depth=1,
            status=PaperStatus.READY,
            last_completed_step=StepName.EXPLORE,
        )
        stub = await make_paper(
            session, title="stub", doi="10.5555/r8-rp-stub", min_depth=9, status=PaperStatus.QUEUED
        )
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=1, state=ExplorationRunState.ACTIVE)
        session.add(run)
        await session.flush()
        await make_item(
            session,
            seed,
            state=QueueItemState.DONE,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run.id,
        )
        await make_item(
            session,
            ref,
            state=QueueItemState.DONE,
            priority=Priority.exploration(1),
            depth=1,
            exploration_run_id=run.id,
        )
        cite(session, seed.id, ref.id)
        cite(session, seed.id, stub.id)
        cite(session, seed.id, seed.id)  # self-citation edge
        seed_id, ref_id, stub_id = seed.id, ref.id, stub.id
        # What the API's add-paper does for a re-added seed: a full PROCESS item at depth 0.
        await PgEnqueuer(session)(
            paper_id=seed_id,
            kind=QueueItemKind.PROCESS,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run.id,
            enqueued_by=None,  # system enqueue; a user id would need a users row
        )

    claimed = await _drain(dispatcher)

    assert claimed == 2  # the reprocessed seed and the stub — the ready reference was not enqueued
    async with db_sm() as session:
        items = (await session.execute(select(QueueItem))).scalars().all()
        ref_items = [item for item in items if item.paper_id == ref_id]
        # never re-enqueued: the only item is the old, terminal one
        assert len(ref_items) == 1 and ref_items[0].state is QueueItemState.DONE
        ref_paper = await get_paper(session, ref_id)
        assert ref_paper.status is PaperStatus.READY
        assert ref_paper.min_depth == 1
        assert ref_paper.last_completed_step is StepName.EXPLORE
        stub_paper = await get_paper(session, stub_id)
        assert stub_paper.status is PaperStatus.READY
        assert stub_paper.min_depth == 1
    timings = await _timings_by_paper(db_sm)
    assert timings.get(ref_id, Counter()) == Counter()  # the ready reference was not re-processed
    assert timings[seed_id] == Counter({name: 1 for name in PIPELINE_ORDER})  # re-explored, once
    assert timings[stub_id] == Counter({name: 1 for name in PIPELINE_ORDER})
