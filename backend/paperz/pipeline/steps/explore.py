"""The ``explore`` pipeline step (design §5, §6.6; T7, prefetch B1).

When the paper's ``min_depth < max_depth`` (``exploration.max_depth`` from the ``settings``
table, default 1 — the sprint-1 close decision, migration 0006), the step enqueues every
**resolved** citation (``citations`` rows with
``cited_id``) of the paper with ``ctx.enqueue``: kind ``process``, priority
``Priority.exploration(new_depth)``, depth ``new_depth = min(ctx.depth, paper.min_depth) + 1``
(the shorter of the item's depth and ``min_depth``, so no item deeper than ``max_depth`` is
ever created), linked to the current exploration run, enqueued by the system
(``enqueued_by=None``). Each cited paper's ``min_depth`` is lowered when the new path is
shorter. A cited paper that is already ``ready`` is **never** enqueued as a full ``process``
(R8, live incident 2026-12-05: two seeds citing each other were re-processed in an endless
loop because a fresh item resets ``last_completed_step``): it is re-enqueued with
``start_step=StepName.EXPLORE`` only when its ``min_depth`` dropped below ``max_depth``, so just
its expansion re-runs (design §6.6: "if a paper's ``min_depth`` decreases ... and it is already
``ready``, exploration re-runs for it"); otherwise nothing is enqueued for it. The paper itself
is never enqueued (self-citation edges exist in the data).

**Prefetch (B1):** before enqueueing, the cited papers that will actually be enqueued (full
``process`` or ``explore``-only) are prefetched with chunked S2 batch calls (embedded references
included), so their own ``resolve`` steps hit the per-identifier S2 cache instead of costing
one call per paper. A failed or throttled prefetch never fails the step: the children simply
resolve individually later (``SourceUnavailable`` handling is unchanged).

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

import logging
from collections.abc import Mapping, Sequence

from sqlalchemy import select

from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, SourceName
from paperz.contracts.pipeline import Priority, StepContext, StepName, StepResult
from paperz.contracts.sources import ExternalIds, SourceClient, SourceError
from paperz.models.papers import Citation, Paper
from paperz.pipeline.max_depth import DEFAULT_EXPLORATION_MAX_DEPTH, exploration_max_depth
from paperz.pipeline.run_counts import refresh_run

__all__ = ["DEFAULT_EXPLORATION_MAX_DEPTH", "ExploreStep", "exploration_max_depth"]

logger = logging.getLogger(__name__)


def _ids_of(paper: Paper) -> ExternalIds:
    return ExternalIds(
        doi=paper.doi,
        arxiv_id=paper.arxiv_id,
        s2_id=paper.s2_id,
        pmid=paper.pmid,
        pmcid=paper.pmcid,
    )


class ExploreStep:
    """The ``explore`` step: enqueue the paper's resolved citations one depth further."""

    name = StepName.EXPLORE

    def __init__(self, *, clients: Mapping[SourceName, SourceClient] | None = None) -> None:
        self._clients = clients

    async def _prefetch(self, cited_papers: Sequence[Paper]) -> None:
        """Batch-prefetch the cited papers that will actually be enqueued (B1), so their
        ``resolve`` steps are served from the per-identifier S2 cache. Never raises: a failed
        or throttled prefetch just means the children resolve individually later."""
        s2 = self._clients.get(SourceName.S2) if self._clients is not None else None
        if s2 is None:
            return
        identifiers = []
        seen: set[str] = set()
        for cited in cited_papers:
            # One id per paper (highest priority) is enough: the S2 client caches each result under
            # all of the paper's ids, and extra ids would only waste batch capacity.
            ids = _ids_of(cited).identifiers()
            if ids and str(ids[0]) not in seen:
                seen.add(str(ids[0]))
                identifiers.append(ids[0])
        if not identifiers:
            return
        try:
            # The client chunks to its batch size (<= 500 ids per request) and serves whatever
            # is already cached without HTTP.
            await s2.get_papers(identifiers)
        except SourceError as exc:
            logger.warning(
                "explore: prefetching %d cited papers failed (%s); "
                "they will resolve individually later",
                len(identifiers),
                exc,
            )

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
            # Decide first which cited papers are enqueued at all (R8): a ``ready`` (processed)
            # cited paper is only ever re-enqueued for expansion — never as a full ``process``,
            # which would insert a fresh item (resetting ``last_completed_step``) and re-run
            # resolve/parse/analyze on an already-processed paper — and the paper itself is
            # never enqueued (self-citation edges exist in the data).
            to_enqueue: list[tuple[Paper, StepName | None]] = []
            for cited in cited_papers:
                if cited.id == paper.id:
                    continue  # self-citation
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
                if cited.status == PaperStatus.READY:
                    # Already processed: re-run only the expansion when the shorter path makes
                    # the paper explorable again (``min_depth`` dropped below ``max_depth``,
                    # design §6.6). Otherwise nothing — enqueueing a full ``process`` item here
                    # is what re-processed ``ready`` papers endlessly (live incident
                    # 2026-12-05: two seeds citing each other).
                    if lowered and cited.min_depth < max_depth:
                        to_enqueue.append((cited, StepName.EXPLORE))
                    continue
                # Not processed yet: a stub, or a paper whose open item is still working through
                # the pipeline (the enqueuer then only updates that item — priority/depth —
                # without resetting progress). Full ``process`` item, as before.
                to_enqueue.append((cited, None))
            # Prefetch (B1) before enqueueing, so the children's resolve steps hit the cache.
            await self._prefetch([cited for cited, _ in to_enqueue])
            for cited, start_step in to_enqueue:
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
