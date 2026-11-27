"""The ``pdf_search`` pipeline step (design §5, §6.3; T7).

If the paper already has a PDF (``pdf_status`` ``found``/``uploaded``, or a ``pdf`` artifact),
the step continues without touching the network. Otherwise it calls T5's
:func:`~paperz.pipeline.pdf_fetch.find_and_fetch_pdf`, which tries the paper's OA PDF
candidates in the design §6.3 order and stores the first valid one. When nothing is found the
paper's status becomes ``needs_pdf``, the queue item is **detached from its exploration run**
(a parked item is no longer pending work of the run; it re-enters the queue only via
``resume_after_pdf`` or a manual re-add, which sets its own run link — and explore never
re-enqueues ``needs_pdf`` papers), the run's counts are refreshed, and the step returns
``StepResult.park("needs_pdf")`` — the item becomes ``parked`` (design §5).

:class:`~paperz.contracts.sources.SourceUnavailable` propagates from
:func:`~paperz.pipeline.pdf_fetch.find_and_fetch_pdf`: the runner defers the item instead of
parking it as ``needs_pdf`` during a source outage.

The step runs inside the runner's per-step transaction and never commits.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import PdfCandidateProvider
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.pdf_fetch import find_and_fetch_pdf
from paperz.pipeline.run_counts import refresh_run

__all__ = ["PdfSearchStep"]


class PdfSearchStep:
    """The ``pdf_search`` step: find and store the paper's open-access PDF, or park it."""

    name = StepName.PDF_SEARCH

    def __init__(
        self,
        *,
        pdf_candidates: PdfCandidateProvider,
        blob_store: BlobStore,
        settings: Settings,
    ) -> None:
        self._pdf_candidates = pdf_candidates
        self._blob_store = blob_store
        self._settings = settings

    async def run(self, ctx: StepContext) -> StepResult:
        session: AsyncSession = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        if paper.pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED):
            return StepResult.proceed()
        has_pdf = (
            await session.execute(
                select(func.count())
                .select_from(Artifact)
                .where(Artifact.paper_id == paper.id, Artifact.kind == ArtifactKind.PDF)
            )
        ).scalar_one()
        if has_pdf:
            # A pdf artifact without the status flag (e.g. attached out of band): keep it.
            paper.pdf_status = PdfStatus.FOUND
            await session.flush()
            return StepResult.proceed()

        artifact = await find_and_fetch_pdf(
            session,
            paper,
            provider=self._pdf_candidates,
            store=self._blob_store,
            settings=self._settings,
        )
        if artifact is not None:
            return StepResult.proceed()

        paper.status = PaperStatus.NEEDS_PDF
        item = await session.get(QueueItem, ctx.queue_item_id)
        if item is not None:
            # A parked item leaves the exploration run: it is no longer pending work of the run
            # and re-enters the queue only via ``resume_after_pdf`` (or a manual re-add), which
            # sets its own run link when it reactivates the parked row. The run's paper set still
            # includes the paper (via ``discovered_from``, see run_counts), so its ``needs_pdf``
            # count is kept.
            item.exploration_run_id = None
        await session.flush()
        if ctx.exploration_run_id is not None:
            await refresh_run(session, ctx.exploration_run_id, ctx.publish)
        return StepResult.park("needs_pdf")
