"""Review tests (T7): exploration depth invariants and build_steps wiring.

The depth invariant: no queue item may ever be created deeper than ``exploration.max_depth``.
When a paper's ``min_depth`` was lowered after its item was created (shorter path found), the
item's ``ctx.depth`` can be larger than ``min_depth``; explore must base the children's depth on
``min(ctx.depth, paper.min_depth) + 1``, never on ``ctx.depth + 1`` alone.

These tests are expected to PASS (regression coverage for the invariant-preserving reading).
"""

import uuid

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SettingKey, SourceName
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import PIPELINE_ORDER, Priority, StepContext, StepName
from paperz.core.settings import Settings
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.pipeline.base import NoopStep
from paperz.pipeline.steps import ExploreStep, build_steps

pytestmark = pytest.mark.db


@pytest.fixture
async def max_depth_2(db_session: AsyncSession) -> None:
    """These review tests exercise depth-2 semantics; set ``exploration.max_depth = 2``
    explicitly (the seeded default is 1 since C1, migration 0006)."""
    await db_session.execute(
        update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
    )
    await db_session.flush()


def _ctx(
    session: AsyncSession, paper_id: uuid.UUID, depth: int, enqueuer: RecordingEnqueuer
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=None,
        session=session,
        enqueue=enqueuer,
        publish=RecordingPublisher(),
    )


async def _seed_with_citation(
    db_session: AsyncSession, *, min_depth: int, cited_min_depth: int = 9
) -> tuple[Paper, Paper]:
    seed = Paper(
        title="rv7 depth seed",
        doi="10.5555/rv7-depth-seed",
        min_depth=min_depth,
        status=PaperStatus.EXPLORING,
    )
    cited = Paper(
        title="rv7 depth cited",
        doi="10.5555/rv7-depth-cited",
        min_depth=cited_min_depth,
        status=PaperStatus.QUEUED,
    )
    db_session.add_all([seed, cited])
    await db_session.flush()
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    return seed, cited


async def test_explore_bases_depth_on_min_depth_not_stale_item_depth(
    db_session: AsyncSession, max_depth_2: None
) -> None:
    """Item depth 2, but the paper's min_depth was lowered to 0 (re-added as a seed) and
    max_depth is 2: children must be enqueued at depth 1, never at depth 3."""
    seed, cited = await _seed_with_citation(db_session, min_depth=0)
    enqueuer = RecordingEnqueuer()

    await ExploreStep().run(_ctx(db_session, seed.id, depth=2, enqueuer=enqueuer))

    call = enqueuer.items[cited.id]
    assert call.depth == 1, f"depth {call.depth}: must be min(ctx.depth=2, min_depth=0)+1 = 1"
    assert call.priority == Priority.exploration(1)
    row = (await db_session.execute(select(Paper).where(Paper.id == cited.id))).scalar_one()
    assert row.min_depth == 1


async def test_explore_never_enqueues_deeper_than_max_depth(
    db_session: AsyncSession, max_depth_2: None
) -> None:
    """Item depth 2 with min_depth lowered to 1, max_depth 2: children at depth 2, not 3."""
    seed, cited = await _seed_with_citation(db_session, min_depth=1)
    enqueuer = RecordingEnqueuer()

    await ExploreStep().run(_ctx(db_session, seed.id, depth=2, enqueuer=enqueuer))

    call = enqueuer.items[cited.id]
    assert call.depth == 2, f"depth {call.depth}: must be min(2, 1)+1 = 2, never 3"


def test_build_steps_wiring(settings: Settings) -> None:
    """build_steps() exposes exactly the pipeline order; parse/analyze stay no-ops; the real
    steps carry their step names."""
    steps = build_steps(
        settings=settings,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
    )
    assert set(steps) == set(PIPELINE_ORDER)
    assert isinstance(steps[StepName.PARSE], NoopStep)
    assert isinstance(steps[StepName.ANALYZE], NoopStep)
    assert steps[StepName.RESOLVE].name == StepName.RESOLVE
    assert steps[StepName.PDF_SEARCH].name == StepName.PDF_SEARCH
    assert steps[StepName.EXPLORE].name == StepName.EXPLORE
