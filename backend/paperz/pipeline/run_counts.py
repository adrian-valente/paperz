"""Exploration-run progress counts (design §4.6, §6.6).

An :class:`~paperz.models.queue.ExplorationRun` tracks how far the exploration of one seed got.
``exploration_runs.counts`` holds ``discovered`` / ``queued`` / ``ready`` / ``needs_pdf`` /
``failed`` / ``unexplored``; this module keeps it fresh:

- :func:`compute_run_counts` derives the counts from the run's papers — the seed, the papers of
  its queue items, and every paper discovered from them (the ``discovered_from`` closure) —
  bucketed by current ``status``: ``ready``, ``needs_pdf``, ``failed``, ``queued`` for
  everything still in flight, and ``unexplored`` for the reference stubs discovered **beyond the
  current max depth**, which have no queue item and will not get one at that depth (they were
  the "998 queued papers that will never be processed" on the live run, so they count as
  ``unexplored`` for the progress bar to reach 100%).
- :func:`refresh_run` stores the counts on the run, marks the run ``done`` once it has no open
  (queued/running/parked) items left, and publishes ``ExplorationRunChanged`` on the caller's
  transaction. The explore step calls it at its end and the pdf_search step when it parks a
  paper, so the counts never go stale while the queue drains; the runs API calls the same helper
  when it lists runs.

Both run **inside the caller's transaction** (like every pipeline/queue write) and never commit.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ExplorationRunState, PaperStatus, QueueItemState
from paperz.contracts.events import ExplorationRunChanged
from paperz.contracts.pipeline import EventPublisher
from paperz.models.papers import Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline.max_depth import exploration_max_depth

__all__ = [
    "OPEN_ITEM_STATES",
    "RUN_COUNT_KEYS",
    "compute_run_counts",
    "refresh_run",
]

#: The count keys stored in ``exploration_runs.counts`` (design §6.6). The status buckets
#: (``ready`` / ``needs_pdf`` / ``failed`` / ``queued`` / ``unexplored``) partition
#: ``discovered``.
RUN_COUNT_KEYS: tuple[str, ...] = (
    "discovered",
    "queued",
    "ready",
    "needs_pdf",
    "failed",
    "unexplored",
)

#: Queue-item states that keep an exploration run open (parked ``needs_pdf`` papers can still be
#: resumed by an upload, so they are open, not terminal).
OPEN_ITEM_STATES: tuple[QueueItemState, ...] = (
    QueueItemState.QUEUED,
    QueueItemState.RUNNING,
    QueueItemState.PARKED,
)


#: The papers of an exploration run: the seed, every paper with a queue item linked to the run,
#: and every paper *discovered from* those (the ``discovered_from`` closure, computed in Python —
#: exploration depth bounds it) — stub papers created by the run's resolve steps count as
#: discovered even when they were never enqueued (e.g. the references of a paper that parked as
#: ``needs_pdf``, whose item is detached from the run on park).
async def _run_paper_ids(session: AsyncSession, run_id: UUID) -> list[UUID]:
    ids: set[UUID] = set()
    run = await session.get(ExplorationRun, run_id)
    if run is not None:
        ids.add(run.seed_paper_id)
    item_papers = (
        (
            await session.execute(
                select(QueueItem.paper_id).where(QueueItem.exploration_run_id == run_id).distinct()
            )
        )
        .scalars()
        .all()
    )
    ids.update(item_papers)
    while True:
        children = (
            (await session.execute(select(Paper.id).where(Paper.discovered_from.in_(ids))))
            .scalars()
            .all()
        )
        new = set(children) - ids
        if not new:
            return list(ids)
        ids |= new


async def compute_run_counts(session: AsyncSession, run_id: UUID) -> dict[str, int]:
    """Derive the run's counts from its papers (see :func:`_run_paper_ids`).

    ``discovered`` is the number of distinct papers of the run (the seed included, plus every
    paper discovered from them); every paper is then bucketed into exactly one of the status
    buckets, so the buckets sum to ``discovered``:

    - ``ready`` / ``needs_pdf`` / ``failed`` by current status;
    - ``unexplored`` for papers with **no queue item** whose ``min_depth`` is deeper than the
      current ``exploration.max_depth`` — reference stubs discovered beyond the max depth, which
      no explore step will ever enqueue at that depth (this is what keeps the progress bar
      honest: they are discovered, but they are not pending work);
    - ``queued`` for everything else still in flight or awaiting enqueue (stubs of papers that
      are themselves queued/parked and may still expand).
    """
    paper_ids = await _run_paper_ids(session, run_id)
    counts: dict[str, int] = dict.fromkeys(RUN_COUNT_KEYS, 0)
    if not paper_ids:
        return counts
    papers = (await session.execute(select(Paper).where(Paper.id.in_(paper_ids)))).scalars().all()
    item_papers = set(
        (
            await session.execute(
                select(QueueItem.paper_id).where(QueueItem.paper_id.in_(paper_ids)).distinct()
            )
        )
        .scalars()
        .all()
    )
    max_depth = await exploration_max_depth(session)
    for paper in papers:
        counts["discovered"] += 1
        if paper.status == PaperStatus.READY:
            counts["ready"] += 1
        elif paper.status == PaperStatus.NEEDS_PDF:
            counts["needs_pdf"] += 1
        elif paper.status == PaperStatus.FAILED:
            counts["failed"] += 1
        elif paper.id not in item_papers and paper.min_depth > max_depth:
            counts["unexplored"] += 1
        else:
            counts["queued"] += 1
    return counts


async def refresh_run(
    session: AsyncSession, run_id: UUID, publish: EventPublisher
) -> ExplorationRun:
    """Recompute and store the run's counts, close the run when it has no open items left, and
    publish ``ExplorationRunChanged`` on the caller's transaction.

    The run is marked ``done`` only while it is ``active`` — a paused or cancelled run keeps its
    state. Raises ``LookupError`` for an unknown run id.
    """
    run = (
        await session.execute(
            select(ExplorationRun).where(ExplorationRun.id == run_id).with_for_update()
        )
    ).scalar_one_or_none()
    if run is None:
        raise LookupError(f"exploration run {run_id} not found")
    counts = await compute_run_counts(session, run_id)
    run.counts = counts
    open_items = (
        await session.execute(
            select(func.count())
            .select_from(QueueItem)
            .where(
                QueueItem.exploration_run_id == run_id,
                QueueItem.state.in_(OPEN_ITEM_STATES),
            )
        )
    ).scalar_one()
    if open_items == 0 and run.state == ExplorationRunState.ACTIVE:
        run.state = ExplorationRunState.DONE
    await session.flush()
    await publish(
        ExplorationRunChanged(
            run_id=run.id,
            seed_paper_id=run.seed_paper_id,
            state=run.state,
            counts=counts,
        )
    )
    return run
