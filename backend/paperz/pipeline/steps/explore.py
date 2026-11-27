"""The ``explore`` pipeline step (design §5, §6.6; T7).

When the paper's ``min_depth < max_depth`` (``exploration.max_depth`` from the ``settings``
table, default 2), the step enqueues every **resolved** citation (``citations`` rows with
``cited_id``) of the paper with ``ctx.enqueue``: kind ``process``, priority
``Priority.exploration(new_depth)``, depth ``new_depth = min(ctx.depth, paper.min_depth) + 1``
(the shorter of the item's depth and ``min_depth``, so no item deeper than ``max_depth`` is
ever created), linked to the current exploration run, enqueued by the system
(``enqueued_by=None``). Each cited paper's ``min_depth`` is lowered when the new path is
shorter. A cited paper that is already ``ready`` and whose ``min_depth`` dropped below
``max_depth`` is re-enqueued with ``start_step=StepName.EXPLORE`` only, so just its expansion
re-runs (design §6.6: "if a paper's ``min_depth`` decreases ... and it is already ``ready``,
exploration re-runs for it").

Papers in ``needs_pdf`` are never expanded — they park at ``pdf_search`` before ``explore``
would run; the guard here is defensive. Cited papers in ``needs_pdf`` or ``failed`` are **not
enqueued** either (design §5/§6.7: a parked ``needs_pdf`` item re-enters only via
``resume_after_pdf`` after a PDF upload — enqueueing would reactivate it — and a ``failed``
paper waits for a manual retry); their ``min_depth`` is still lowered when the new path is
shorter. Depth-``max_depth`` papers are processed but not expanded, so no item deeper than
``max_depth`` is ever created.

At the end the step refreshes the exploration run's counts (``refresh_run``) and publishes
``ExplorationRunChanged``. The step runs inside the runner's per-step transaction and never
commits.
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, SettingKey
from paperz.contracts.pipeline import Priority, StepContext, StepName, StepResult
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.pipeline.run_counts import refresh_run

__all__ = ["DEFAULT_EXPLORATION_MAX_DEPTH", "ExploreStep", "exploration_max_depth"]

#: Fallback when the ``settings`` row is missing (migration 0002 seeds it with 2).
DEFAULT_EXPLORATION_MAX_DEPTH = 2


async def exploration_max_depth(session: AsyncSession) -> int:
    """The configured ``exploration.max_depth`` (design §6.6), default
    :data:`DEFAULT_EXPLORATION_MAX_DEPTH`."""
    value = (
        await session.execute(
            select(Setting.value).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
        )
    ).scalar_one_or_none()
    if value is None:
        return DEFAULT_EXPLORATION_MAX_DEPTH
    try:
        return int(value)
    except (TypeError, ValueError):
        return DEFAULT_EXPLORATION_MAX_DEPTH


class ExploreStep:
    """The ``explore`` step: enqueue the paper's resolved citations one depth further."""

    name = StepName.EXPLORE

    async def run(self, ctx: StepContext) -> StepResult:
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        max_depth = await exploration_max_depth(session)

        if (
            paper.min_depth < max_depth
            and paper.status != PaperStatus.NEEDS_PDF
            and paper.pdf_status != PdfStatus.NOT_FOUND
        ):
            cited_ids = (
                (
                    await session.execute(
                        select(Citation.cited_id).where(
                            Citation.citing_id == paper.id, Citation.cited_id.is_not(None)
                        )
                    )
                )
                .scalars()
                .all()
            )
            cited_papers = (
                (await session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
                .scalars()
                .all()
            )
            # The paper's effective depth: the queue item's depth and ``min_depth`` are kept in
            # sync by the enqueuer, but a ``min_depth`` lowered after the item was created wins
            # (shorter path), so never enqueue deeper than ``min_depth + 1`` — that is what keeps
            # exploration from ever going past ``max_depth``.
            new_depth = min(ctx.depth, paper.min_depth) + 1
            for cited in cited_papers:
                lowered = new_depth < cited.min_depth
                if lowered:
                    cited.min_depth = new_depth
                if cited.status in (PaperStatus.NEEDS_PDF, PaperStatus.FAILED):
                    # Never auto-(re-)enqueue these (design §5, §6.7): a ``needs_pdf`` paper's open
                    # item is parked and re-enters the queue only via ``resume_after_pdf`` after a
                    # PDF upload (enqueueing it here would make the T6 enqueuer reactivate the
                    # parked row), and a ``failed`` paper waits for a manual retry in the UI.
                    # A shorter path still lowers its ``min_depth``.
                    continue
                start_step = (
                    StepName.EXPLORE
                    if cited.status == PaperStatus.READY and lowered and cited.min_depth < max_depth
                    else None
                )
                await ctx.enqueue(
                    paper_id=cited.id,
                    kind=QueueItemKind.PROCESS,
                    priority=Priority.exploration(new_depth),
                    depth=new_depth,
                    exploration_run_id=ctx.exploration_run_id,
                    enqueued_by=None,
                    start_step=start_step,
                )
            await session.flush()

        if ctx.exploration_run_id is not None:
            await refresh_run(session, ctx.exploration_run_id, ctx.publish)
        return StepResult.proceed()
