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

**Unpaywall second pass (B1 review):** the first pass only queries Unpaywall when no other
candidate exists, so an OA copy elsewhere could be missed when an id-derived candidate existed
but failed to download. If every first-pass candidate failed, the step asks the provider for its
Unpaywall candidates (``unpaywall_candidates``, when it has them) and tries those before
declaring ``needs_pdf``.

**Abstract-basis classification (U2):** right before parking, the step calls the injected
``on_needs_pdf`` hook (wired in :func:`paperz.pipeline.steps.build_steps` to the analyze package's
``classify_type`` sub-step, so this module never imports the analyze package). The hook classifies
the type from the title + abstract when the paper has an abstract, recording the basis in the
row's ``prompt_version``. No ``papers`` row write is pending across the hook's LLM call:
``find_and_fetch_pdf`` leaves ``pdf_status`` unflushed on the no-artifact path and the hook runs
under ``session.no_autoflush``; the step flushes ``pdf_status = not_found`` together with
``status = needs_pdf`` only after the hook. :class:`~paperz.contracts.llm.LlmUnavailable` and
:class:`~paperz.contracts.llm.LlmError` are caught and logged — **parking is never blocked by the
LLM** (the classification can be retried by reprocessing ``analyze``); the item then parks as
today.

:class:`~paperz.contracts.sources.SourceUnavailable` propagates from
:func:`~paperz.pipeline.pdf_fetch.find_and_fetch_pdf`: the runner defers the item instead of
parking it as ``needs_pdf`` during a source outage.

The step runs inside the runner's per-step transaction and never commits.

**Last-searched timestamp (T48, sprint 4):** every time the step actually runs a search (found or
not) it sets ``papers.pdf_searched_at``, which the Needs-PDF page shows as "last searched" and the
optional periodic re-search (``settings['pdf.research']``, off by default) uses to pick stale
papers. A search that defers on ``SourceUnavailable`` is not recorded — the retry sets it.
"""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus
from paperz.contracts.llm import LlmError, LlmUnavailable
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import ExternalIds, PdfCandidate, PdfCandidateProvider
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.pdf_fetch import find_and_fetch_pdf
from paperz.pipeline.run_counts import refresh_run

__all__ = ["NeedsPdfHook", "PdfSearchStep"]

logger = logging.getLogger(__name__)

#: Hook called right before the step parks a paper as ``needs_pdf`` (U2). In production it is the
#: abstract-basis type classification of the analyze package, injected by
#: :func:`paperz.pipeline.steps.build_steps` (this module must not import the analyze package).
#: It runs in the step's transaction and may write analysis rows; ``LlmUnavailable``/``LlmError``
#: are caught by the step so parking is never blocked.
NeedsPdfHook = Callable[[StepContext], Awaitable[None]]


class _FixedCandidatesProvider:
    """Adapts a fixed candidate list (the Unpaywall second pass) to the ``PdfCandidateProvider``
    protocol."""

    def __init__(self, candidates: list[PdfCandidate]) -> None:
        self._candidates = candidates

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        return list(self._candidates)


class PdfSearchStep:
    """The ``pdf_search`` step: find and store the paper's open-access PDF, or park it."""

    name = StepName.PDF_SEARCH

    def __init__(
        self,
        *,
        pdf_candidates: PdfCandidateProvider,
        blob_store: BlobStore,
        settings: Settings,
        on_needs_pdf: NeedsPdfHook | None = None,
    ) -> None:
        self._pdf_candidates = pdf_candidates
        self._blob_store = blob_store
        self._settings = settings
        self._on_needs_pdf = on_needs_pdf

    async def _unpaywall_second_pass(self, session: AsyncSession, paper: Paper) -> Artifact | None:
        """Second pass: if every first-pass candidate failed download/validation, query Unpaywall
        and try its candidates before declaring ``needs_pdf``. ``SourceUnavailable`` propagates
        (the runner defers); providers without ``unpaywall_candidates`` just skip the pass."""
        second_pass = getattr(self._pdf_candidates, "unpaywall_candidates", None)
        if second_pass is None:
            return None
        ids = ExternalIds(
            doi=paper.doi,
            arxiv_id=paper.arxiv_id,
            s2_id=paper.s2_id,
            pmid=paper.pmid,
            pmcid=paper.pmcid,
        )
        candidates = await second_pass(ids)
        if not candidates:
            return None
        return await find_and_fetch_pdf(
            session,
            paper,
            provider=_FixedCandidatesProvider(candidates),
            store=self._blob_store,
            settings=self._settings,
        )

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
        if artifact is None:
            # Unpaywall second pass (B1 review): try Unpaywall's OA locations when every
            # first-pass candidate failed.
            artifact = await self._unpaywall_second_pass(session, paper)
        # T48 (sprint 4): record when this search ran (found or not) — the Needs-PDF page's
        # "last searched" and the optional periodic re-search read ``papers.pdf_searched_at``.
        # (A ``SourceUnavailable`` above rolls the step back, so a deferred search is not
        # recorded; the retry sets it.)
        paper.pdf_searched_at = datetime.now(UTC)
        if artifact is not None:
            return StepResult.proceed()

        # U2: right before parking, give the injected hook a chance to classify the type from
        # the title + abstract (the paper has no PDF, so no full-text analysis is possible).
        # The hook runs before any ``papers`` write is flushed — find_and_fetch_pdf leaves
        # ``pdf_status`` pending unflushed on the no-artifact path, and no_autoflush keeps it
        # that way across the hook's own queries — so no ``papers`` row lock is held across its
        # LLM call. LLM failures never block parking (the classification can be retried by
        # reprocessing `analyze`).
        if self._on_needs_pdf is not None:
            try:
                with session.no_autoflush:
                    await self._on_needs_pdf(ctx)
            except LlmUnavailable as exc:
                logger.warning(
                    "pdf_search: abstract-basis classification skipped (LLM unavailable) for "
                    "paper %s: %s",
                    paper.id,
                    exc,
                )
            except LlmError as exc:
                logger.warning(
                    "pdf_search: abstract-basis classification failed for paper %s: %s",
                    paper.id,
                    exc,
                )

        # Park: the pdf_status write (not_found, pending from find_and_fetch_pdf) and the
        # status flip flush together, after the hook.
        paper.status = PaperStatus.NEEDS_PDF
        paper.pdf_status = PdfStatus.NOT_FOUND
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
