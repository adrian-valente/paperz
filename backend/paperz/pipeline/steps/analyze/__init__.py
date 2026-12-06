"""The ``analyze`` pipeline step: an orchestrator of :class:`AnalysisSubstep` sub-steps
(design §6.5; planning/2026-11-28-sprint-2.md T21a/T21b).

T21a implements ``classify_type``, ``summarize`` and ``embed`` here; T21b implements
``classify_citations`` and ``extract_artifacts`` in this same package; sprint 3's T32 implements
``label`` here. All code against this
module only. The orchestrator runs the sub-steps it was given
in :data:`~paperz.contracts.analysis.ANALYSIS_ORDER` (type → summary → citation types → artifacts
→ embeddings; the order matters because the summary uses the effective type and the embedding
uses the summary's tldr), **skipping each sub-step whose :meth:`~AnalysisSubstep.is_current` is
true** — so a crash mid-analyze or a reprocess resumes cheaply instead of redoing everything.

Behaviour:

- A paper **without parsed text and without a PDF** (no ``paper_texts`` row AND ``pdf_status``
  not ``found``/``uploaded`` AND no ``pdf`` artifact — the state of a paper parked at
  ``pdf_search``) is **not fully analyzed** (summaries, citation types, artifacts and embeddings
  need the text), but the step runs **the abstract-basis sub-steps** — type classification (U2),
  labelling (T32) and the paper embedding (T44) — from title + abstract, recorded as
  ``|basis=abstract`` in the rows' ``prompt_version`` / on ``papers.embedding_model``, so existing
  parked papers can be backfilled with a reprocess of ``analyze``. The branch is keyed on the
  paper's text/PDF state, **not** on ``paper.status``:
  the runner's ``_begin_step`` commits the in-step status (``analyzing``) before the step body
  runs, so a parked paper must be recognizable here through the real runner too. When those rows
  are already current the step does nothing.
- The step honours its queue item's ``analysis_substeps`` (T29/T32): when set, only those
  sub-steps run (still each skipped when current) — the labelling backfill enqueues
  ``[label]`` so it never re-runs the other, possibly stale, sub-steps.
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
``citation_classifications``, ``artifacts``, ``chunks``, ``paper_labels``, ...), which only this
step touches. On top of that, the sub-step loop runs under ``session.no_autoflush`` and the
sub-steps stage their rows without an explicit flush, with one final flush after the last sub-step:
an INSERT into a ``papers``-referencing table takes a FOR KEY SHARE lock on the ``papers`` row
(FK check), so flushing a sub-step's row early would hold that lock across every later sub-step's
LLM call (e.g. ``label``'s). Rows staged by an earlier sub-step of the same run are still visible
to the later ones through the ``include_pending=True`` reads (``common.py`` / ``currency.py``).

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
from paperz.models.queue import QueueItem
from paperz.pipeline.steps.analyze.check_references import CheckReferencesSubstep
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.common import has_pdf
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.pipeline.steps.analyze.label import LabelSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep

__all__ = ["AnalyzeStep", "default_substeps"]


def default_substeps(
    *, prompts: PromptRepo, settings_reader: SettingsReader
) -> list[AnalysisSubstep]:
    """The default sub-step list: the full :data:`~paperz.contracts.analysis.ANALYSIS_ORDER`
    (classify_type, summarize, label, check_references, classify_citations, extract_artifacts,
    embed).

    T21a's sub-steps and T32's ``label`` take the injected ``prompts`` / ``settings_reader``
    collaborators; T21b's two read the active template and the model-per-task from the step's
    own session (``prompt_templates`` / the ``llm.models`` setting), so they take no constructor
    arguments — that is the integration contract between the two halves. R6's
    ``check_references`` follows the same session-based pattern.
    """
    return [
        ClassifyTypeSubstep(prompts=prompts, settings_reader=settings_reader),
        SummarizeSubstep(prompts=prompts, settings_reader=settings_reader),
        LabelSubstep(prompts=prompts, settings_reader=settings_reader),
        CheckReferencesSubstep(),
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

    async def _allowed_substeps(self, ctx: StepContext) -> set[AnalysisSubstepName] | None:
        """The sub-steps this run may execute: ``None`` = all of ``ANALYSIS_ORDER``, else the
        queue item's ``analysis_substeps`` (T29/T32: a reprocess restricted to e.g.
        ``[label]`` never runs the other, possibly stale, sub-steps)."""
        item = await ctx.session.get(QueueItem, ctx.queue_item_id)
        if item is None or item.analysis_substeps is None:
            return None
        return set(item.analysis_substeps)

    async def _run_needs_pdf(
        self, ctx: StepContext, paper: Paper, allowed: set[AnalysisSubstepName] | None
    ) -> StepResult:
        """U2/T32/T44: a paper with no parsed text and no PDF (a paper parked at ``pdf_search``)
        gets only the abstract-basis sub-steps — **classify_type, label and embed** (all three
        run from the title + abstract, recorded as ``|basis=abstract`` in the rows'
        ``prompt_version`` / on ``papers.embedding_model``); the other sub-steps need the parsed
        text. :meth:`~ClassifyTypeSubstep.run_from_abstract`,
        :meth:`~LabelSubstep.run_from_abstract` and :meth:`~EmbedSubstep.run_from_abstract` send
        title + abstract only; ``is_current`` (the shared currency rule) skips a current row, and
        ``allowed`` (the queue item's ``analysis_substeps``) restricts which of the three run."""
        analysis_ctx = AnalysisContext(
            paper_id=paper.id,
            queue_item_id=ctx.queue_item_id,
            session=ctx.session,
            llm=self._llm,
            publish=ctx.publish,
        )
        # no_autoflush: sub-step writes stay pending, so no INSERT (whose FK check would lock
        # the ``papers`` row FOR KEY SHARE) is emitted before or across the LLM calls; the
        # final flush below emits them all after the last call.
        with ctx.session.no_autoflush:
            for name in (
                AnalysisSubstepName.CLASSIFY_TYPE,
                AnalysisSubstepName.LABEL,
                AnalysisSubstepName.EMBED,
            ):
                if allowed is not None and name not in allowed:
                    continue
                substep = self._by_name.get(name)
                if substep is None:
                    continue
                if await substep.is_current(analysis_ctx):
                    continue
                await ctx.publish(
                    AnalysisProgress(
                        item_id=ctx.queue_item_id,
                        paper_id=paper.id,
                        substep=name.value,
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
                        f"analyze sub-step {name.value} failed for paper {paper.id}: {exc}"
                    ) from exc
            await ctx.session.flush()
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
            # sub-steps can run (U2 classify_type, T32 label, T44 embed). Keyed on the paper's
            # text/PDF state, not on ``status`` — through the real runner the paper carries the
            # in-step status (``analyzing``) here, and a reprocess of analyze backfills the type,
            # the labels and the embedding.
            return await self._run_needs_pdf(ctx, paper, await self._allowed_substeps(ctx))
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
        allowed = await self._allowed_substeps(ctx)
        # no_autoflush for the whole loop: a sub-step's staged writes must not be flushed by the
        # next sub-step's SELECTs — an INSERT into a ``papers``-referencing table takes a FOR KEY
        # SHARE lock on the ``papers`` row, which would then be held across every later sub-step's
        # LLM call (e.g. ``label``'s). Sub-steps read rows staged earlier in the same run through
        # the ``include_pending=True`` reads (common.py / currency.py); the final flush emits all
        # staged INSERTs after the last LLM call.
        with session.no_autoflush:
            for name in ANALYSIS_ORDER:
                if allowed is not None and name not in allowed:
                    # The queue item restricts the analysis sub-steps (``analysis_substeps``,
                    # e.g. the labelling backfill's ``[label]``): only those run.
                    continue
                substep = self._by_name.get(name)
                if substep is None:
                    continue  # no sub-step registered under this name in this build
                if await substep.is_current(analysis_ctx):
                    continue
                await ctx.publish(
                    AnalysisProgress(
                        item_id=ctx.queue_item_id, paper_id=paper.id, substep=name.value
                    )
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
            await ctx.session.flush()
        return StepResult.proceed()
