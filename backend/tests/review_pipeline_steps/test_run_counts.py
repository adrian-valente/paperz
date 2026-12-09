"""Review tests (T7): exploration-run counts correctness.

``discovered`` must count every distinct paper that has a queue item in the run (a paper with
several items in the run — e.g. re-enqueued at a shorter depth — counts once), and the status
buckets must partition ``discovered``. Expected to PASS.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
)
from paperz.contracts.fakes import RecordingPublisher
from paperz.models.papers import Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline.run_counts import RUN_COUNT_KEYS, compute_run_counts, refresh_run

pytestmark = pytest.mark.db


async def test_run_counts_count_a_paper_once_despite_multiple_items(
    db_session: AsyncSession,
) -> None:
    seed = Paper(title="rv7 rc seed", doi="10.5555/rv7-rc-seed", status=PaperStatus.READY)
    db_session.add(seed)
    await db_session.flush()
    run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
    db_session.add(run)
    await db_session.flush()
    shared = Paper(title="rv7 rc shared", doi="10.5555/rv7-rc-shared", status=PaperStatus.READY)
    db_session.add(shared)
    await db_session.flush()
    # The seed's own item ...
    db_session.add(
        QueueItem(
            paper_id=seed.id,
            kind=QueueItemKind.PROCESS,
            priority=100,
            depth=0,
            exploration_run_id=run.id,
            state=QueueItemState.DONE,
        )
    )
    # ... and the same shared paper enqueued twice in the run (two items, one paper).
    for depth in (1, 2):
        db_session.add(
            QueueItem(
                paper_id=shared.id,
                kind=QueueItemKind.PROCESS,
                priority=40,
                depth=depth,
                exploration_run_id=run.id,
                state=QueueItemState.DONE,
            )
        )
    await db_session.flush()

    counts = await compute_run_counts(db_session, run.id)

    assert counts["discovered"] == 2  # seed + shared paper, not 3 items
    assert counts["ready"] == 2
    assert sum(counts[k] for k in RUN_COUNT_KEYS if k != "discovered") == counts["discovered"]

    # With no open items left, refresh_run closes an active run and publishes the change.
    refreshed = await refresh_run(db_session, run.id, RecordingPublisher())
    assert refreshed.state == ExplorationRunState.DONE
    assert refreshed.counts == counts


async def test_run_counts_exclude_papers_of_other_runs(db_session: AsyncSession) -> None:
    seed = Paper(title="rv7 rc seed2", doi="10.5555/rv7-rc-seed2", status=PaperStatus.READY)
    other = Paper(title="rv7 rc other", doi="10.5555/rv7-rc-other", status=PaperStatus.NEEDS_PDF)
    db_session.add_all([seed, other])
    await db_session.flush()
    run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        QueueItem(
            paper_id=seed.id,
            kind=QueueItemKind.PROCESS,
            priority=100,
            depth=0,
            exploration_run_id=run.id,
            state=QueueItemState.DONE,
        )
    )
    # other paper has an item, but in NO run (exploration_run_id NULL).
    db_session.add(
        QueueItem(
            paper_id=other.id,
            kind=QueueItemKind.PROCESS,
            priority=100,
            depth=0,
            exploration_run_id=None,
            state=QueueItemState.PARKED,
        )
    )
    await db_session.flush()

    counts = await compute_run_counts(db_session, run.id)

    assert counts == {
        "discovered": 1,
        "queued": 0,
        "ready": 1,
        "needs_pdf": 0,
        "failed": 0,
        "unexplored": 0,
    }
