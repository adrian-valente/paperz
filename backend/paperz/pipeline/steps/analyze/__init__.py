"""The ``analyze`` pipeline step: an orchestrator of :class:`AnalysisSubstep` sub-steps
(design §6.5; planning/2026-11-28-sprint-2.md T21a/T21b).

T21a implements ``classify_type``, ``summarize`` and ``embed`` here; T21b implements
``classify_citations`` and ``extract_artifacts`` in this same package, coding against
:mod:`paperz.contracts.analysis` only. The orchestrator runs the sub-steps it was given
in :data:`~paperz.contracts.analysis.ANALYSIS_ORDER` (type → summary → citation types → artifacts
→ embeddings; the order matters because the summary uses the effective type and the embedding
uses the summary's tldr), **skipping each sub-step whose :meth:`~AnalysisSubstep.is_current` is
true** — so a crash mid-analyze or a reprocess resumes cheaply instead of redoing everything.

Behaviour:

- A paper **without parsed text and without a PDF** (no ``paper_texts`` row AND ``pdf_status``
  not ``found``/``uploaded`` AND no ``pdf`` artifact — the state of a paper parked at
  ``pdf_search``) is **not fully analyzed** (summaries, citation types, artifacts and embeddings
  need the text), but the step runs **only the abstract-basis type classification** (U2: title +
  abstract, recorded as ``|basis=abstract`` in the row's ``prompt_version``), so existing parked
  papers can be backfilled with a reprocess of ``analyze``. The branch is keyed on the paper's
  text/PDF state, **not** on ``paper.status``: the runner's ``_begin_step`` commits the in-step
  status (``analyzing``) before the step body runs, so a parked paper must be recognizable here
  through the real runner too. When that row is already current the step does nothing.
- A paper with a PDF but without parsed text (no ``paper_texts`` row — T20's parse step has not
  run for it), or with a ``paper_texts`` row but **zero body sections** (GROBID returned no body;
  analysis needs text) is **not analyzed**: the step returns ``StepResult.proceed()`` and the
  pipeline continues (explore still expands its references).
- Per sub-step that will run, an :class:`~paperz.contracts.events.AnalysisProgress` event is
  published (the queue view's ``current_step`` shows it via SSE).
- Sub-steps write through ``ctx.session`` and **never commit**: the runner owns the transaction of
  the whole ``analyze`` step (one transaction per step, ``contracts.pipeline.StepContext``).
- :class:`~paperz.contracts.llm.LlmUnavailable` propagates unchanged, so the runner defers the
  item without consuming an attempt. :class:`~paperz.contracts.llm.LlmError` (permanent: the output
  failed validation twice, or the taxonomy is broken) is re-raised with the sub-step name in the
  message, so the item fails with a clear error.

**Transaction strategy (row locks):** the whole step is one transaction, so a flushed write holds
its row lock until the step commits. To keep that window short, every sub-step loads what it needs
with plain ``SELECT``s (no ``FOR UPDATE``), makes its LLM call(s), and only then writes — and no
sub-step writes the hot ``papers`` row before the last sub-step's LLM call: the only ``papers``
write of the step is the embed sub-step's (``embedding`` / ``embedding_model`` /
``embedding_summary_version``, the last sub-step, after its own embed call), which is how a
re-summarized paper's outdated embedding is detected without an early ``papers`` write. All other
writes go to the analysis tables (``paper_classifications``, ``summaries``,
``citation_classifications``, ``artifacts``, ``chunks``), which only this step touches.

T21b integration: T21b's two sub-steps (``classify_citations``, ``extract_artifacts``) live in
this package next to T21a's and are imported below by module path; ``default_substeps`` is the
single place where they are added to the default list, so the default is the full
:data:`~paperz.contracts.analysis.ANALYSIS_ORDER`. :class:`AnalyzeStep` also takes an explicit
``substeps`` argument for tests.
"""

from collections.abc import Sequence

from sqlalchemy import func, select

from paperz.contracts.analysis import (
    ANALYSIS_ORDER,
    AnalysisContext,
    AnalysisSubstep,
    AnalysisSubstepName,
)
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.llm import LlmClient, LlmError, PromptRepo
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import PaperSection, PaperText
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.common import has_pdf
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep

__all__ = ["AnalyzeStep", "default_substeps"]


def default_substeps(
    *, prompts: PromptRepo, settings_reader: SettingsReader
) -> list[AnalysisSubstep]:
    """The default sub-step list: the full :data:`~paperz.contracts.analysis.ANALYSIS_ORDER`
    (classify_type, summarize, classify_citations, extract_artifacts, embed).

    T21a's three take the injected ``prompts`` / ``settings_reader`` collaborators; T21b's two
    read the active template and the model-per-task from the step's own session
    (``prompt_templates`` / the ``llm.models`` setting), so they take no constructor arguments —
    that is the integration contract between the two halves.
    """
    return [
        ClassifyTypeSubstep(prompts=prompts, settings_reader=settings_reader),
        SummarizeSubstep(prompts=prompts, settings_reader=settings_reader),
        ClassifyCitationsSubstep(),
        ExtractArtifactsSubstep(),
        EmbedSubstep(settings_reader=settings_reader),
    ]


class AnalyzeStep:
    """The ``analyze`` step: runs the given sub-steps in ``ANALYSIS_ORDER``, skipping the current
    ones, inside the runner's transaction (never commits)."""

    name = StepName.ANALYZE

    def __init__(
        self,
        *,
        llm: LlmClient,
        prompts: PromptRepo,
        settings_reader: SettingsReader,
        substeps: Sequence[AnalysisSubstep] | None = None,
    ) -> None:
        self._llm = llm
        self._substeps = (
            list(substeps)
            if substeps is not None
            else default_substeps(prompts=prompts, settings_reader=settings_reader)
        )
        self._by_name: dict[AnalysisSubstepName, AnalysisSubstep] = {
            substep.name: substep for substep in self._substeps
        }

    async def _run_needs_pdf(self, ctx: StepContext, paper: Paper) -> StepResult:
        """U2: a paper with no parsed text and no PDF (a paper parked at ``pdf_search``) gets
        only the abstract-basis type classification — the other sub-steps need the parsed text.
        :meth:`ClassifyTypeSubstep.run_from_abstract` sends title + abstract only and records
        ``|basis=abstract`` in the row's ``prompt_version``; ``is_current`` (the shared currency
        rule) skips a current row."""
        substep = self._by_name.get(AnalysisSubstepName.CLASSIFY_TYPE)
        if substep is None:
            return StepResult.proceed()
        analysis_ctx = AnalysisContext(
            paper_id=paper.id,
            queue_item_id=ctx.queue_item_id,
            session=ctx.session,
            llm=self._llm,
            publish=ctx.publish,
        )
        if await substep.is_current(analysis_ctx):
            return StepResult.proceed()
        await ctx.publish(
            AnalysisProgress(
                item_id=ctx.queue_item_id,
                paper_id=paper.id,
                substep=AnalysisSubstepName.CLASSIFY_TYPE.value,
            )
        )
        try:
            run_from_abstract = getattr(substep, "run_from_abstract", None)
            if callable(run_from_abstract):
                await run_from_abstract(analysis_ctx)
            else:
                await substep.run(analysis_ctx)
        except LlmError as exc:
            # Same contract as the full path: permanent failure fails the item clearly;
            # LlmUnavailable propagates and the runner defers the item.
            raise LlmError(
                f"analyze sub-step {AnalysisSubstepName.CLASSIFY_TYPE.value} failed for paper "
                f"{paper.id}: {exc}"
            ) from exc
        return StepResult.proceed()

    async def run(self, ctx: StepContext) -> StepResult:
        session = ctx.session
        # Plain SELECT (no FOR UPDATE): the runner locks rows only for its own transition
        # transactions, and this step must not hold a lock on ``papers`` across LLM calls.
        paper = (
            await session.execute(select(Paper).where(Paper.id == ctx.paper_id))
        ).scalar_one_or_none()
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        has_text = (
            await session.execute(select(PaperText.paper_id).where(PaperText.paper_id == paper.id))
        ).first() is not None
        if not has_text and not await has_pdf(session, paper):
            # No parsed text and no PDF (a paper parked at pdf_search): only the abstract-basis
            # classification can run (U2). Keyed on the paper's text/PDF state, not on
            # ``status`` — through the real runner the paper carries the in-step status
            # (``analyzing``) here, and a reprocess of analyze backfills the type.
            return await self._run_needs_pdf(ctx, paper)
        if not has_text:
            # Has a PDF but not parsed yet (no paper_texts row): nothing to analyze; the
            # pipeline continues.
            return StepResult.proceed()
        section_count = (
            await session.execute(
                select(func.count())
                .select_from(PaperSection)
                .where(PaperSection.paper_id == paper.id)
            )
        ).scalar_one()
        if section_count == 0:
            # Parsed (paper_texts) but GROBID returned no body sections: analysis needs text,
            # so skip like an unparsed paper instead of failing the item.
            return StepResult.proceed()

        analysis_ctx = AnalysisContext(
            paper_id=paper.id,
            queue_item_id=ctx.queue_item_id,
            session=session,
            llm=self._llm,
            publish=ctx.publish,
        )
        for name in ANALYSIS_ORDER:
            substep = self._by_name.get(name)
            if substep is None:
                continue  # no sub-step registered under this name in this build
            if await substep.is_current(analysis_ctx):
                continue
            await ctx.publish(
                AnalysisProgress(item_id=ctx.queue_item_id, paper_id=paper.id, substep=name.value)
            )
            try:
                await substep.run(analysis_ctx)
            except LlmError as exc:
                # Permanent failure of one sub-step: fail the item with a clear message (the
                # runner records it as last_error). LlmUnavailable is not caught here — it
                # propagates and the runner defers the item without consuming an attempt.
                raise LlmError(
                    f"analyze sub-step {name.value} failed for paper {paper.id}: {exc}"
                ) from exc
        return StepResult.proceed()
