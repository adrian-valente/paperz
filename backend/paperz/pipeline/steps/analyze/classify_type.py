"""The ``classify_type`` analysis sub-step (design §6.5a; planning T21a; U2 basis fallback).

Input (per T17's ``classify_type`` template): the active ``paper_types`` rows (``{key, name,
description}``), the title, the abstract (``papers.abstract``, else the parsed abstract section),
the introduction and conclusion sections truncated, and the section headings. Output
(:class:`~paperz.schemas.llm_outputs.ClassifyTypeOutput`): ``primary_type``, ``secondary_types``,
``confidence``, ``rationale`` — the type keys are validated against the active taxonomy here (the
output model cannot, admins can add types).

**Basis (U2):** the same prompt and taxonomy are used for both bases, only the inputs differ.
The full-text path (:meth:`ClassifyTypeSubstep.run`, papers with parsed text) sends the
intro/conclusion/headings and stores the plain composite ``prompt_version``. The abstract path
(:meth:`ClassifyTypeSubstep.run_from_abstract` — ``pdf_search`` right before parking a paper as
``needs_pdf``, and the ``analyze`` step on a parked paper) sends only the title + abstract (no
section text) and appends ``|basis=abstract`` to the composite ``prompt_version`` (see
:func:`paperz.pipeline.steps.analyze.currency.with_basis`), so the currency rule treats the row
as current for the parked paper and out of date for a paper that is not parked (re-classified
from the full text once its PDF is parsed). An abstract shorter than :data:`ABSTRACT_MIN_CHARS`
(whitespace-stripped) is not worth an LLM call: the sub-step returns without calling the
provider.

Storage: the ``llm`` row of ``paper_classifications`` is upserted in place (unique per
``(paper_id, source)``); the ``human`` row is **never** touched — when a human override exists it
stays the effective type and the LLM answer is stored next to it as the suggestion (design §3).
The row records the model, the composite ``prompt_version`` (basis part included), the version of
the chosen primary ``paper_types`` row and ``stale = false``, which is exactly what
:meth:`is_current` checks.

The row is only read/locked **after** the LLM call (load → call → write), so no ``papers`` /
``paper_classifications`` row lock is held while the provider is being called.
"""

from collections.abc import Mapping
from typing import Protocol, cast

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, LlmTask, SectionKind
from paperz.contracts.llm import LlmError, PromptRepo
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import PaperClassification
from paperz.pipeline.steps.analyze.common import (
    current_model,
    current_prompt_version,
    llm_classification,
    load_active_paper_types,
    load_paper,
    load_sections,
    paper_abstract,
    paper_type_versions,
    render_task_prompt,
    section_of_kind,
    truncate,
)
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness, with_basis
from paperz.schemas.analysis import ClassificationBasis
from paperz.schemas.llm_outputs import classify_type_output_model

__all__ = ["ABSTRACT_MIN_CHARS", "ClassifyTypeSubstep"]

#: Truncation of the intro / conclusion sent to the model (approximate token caps, so the prompt
#: stays small next to the abstract).
INTRO_MAX_CHARS = 6000
CONCLUSION_MAX_CHARS = 3000

#: Minimum length (characters, whitespace-stripped) of the abstract for an **abstract-basis**
#: classification to be worth an LLM call. Shorter abstracts carry no signal ("We study a
#: thing."); the sub-step then skips without calling the provider.
ABSTRACT_MIN_CHARS = 100


class _ClassifyTypeOutput(Protocol):
    """The shape of the per-call classify_type output model (built by
    :func:`paperz.schemas.llm_outputs.classify_type_output_model`)."""

    primary_type: str
    secondary_types: list[str]
    confidence: float
    rationale: str


class ClassifyTypeSubstep:
    """Classifies the paper's type with the LLM and upserts the ``llm`` classification row."""

    name = AnalysisSubstepName.CLASSIFY_TYPE

    def __init__(self, *, prompts: PromptRepo, settings_reader: SettingsReader) -> None:
        self._prompts = prompts
        self._settings_reader = settings_reader

    async def _prompt_version(
        self, task: LlmTask, taxonomy_versions: Mapping[str, int] | None
    ) -> str:
        """The current composite ``prompt_version`` of ``task`` via the injected ``PromptRepo``."""
        return await current_prompt_version(self._prompts, task, taxonomy_versions)

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """Delegates to the shared currency rule (:mod:`paperz.pipeline.steps.analyze.currency`)
        — the single implementation of "is this output current", which the API's per-output
        staleness markers also read. Current when the ``llm`` row exists, is not stale, and was
        produced with the current model, the active template + taxonomy versions (the composite
        ``prompt_version``, basis part included — U2: ``|basis=abstract`` for a parked
        ``needs_pdf`` paper) and the still-active version of its primary type."""
        states = await analysis_output_staleness(
            ctx.session,
            ctx.paper_id,
            substeps=(AnalysisSubstepName.CLASSIFY_TYPE,),
            models={
                LlmTask.CLASSIFY_TYPE: await current_model(
                    self._settings_reader, LlmTask.CLASSIFY_TYPE
                )
            },
            prompt_version_for=self._prompt_version,
            include_pending=True,
        )
        return states[0].current

    async def run(self, ctx: AnalysisContext) -> None:
        """The full-text path: sections (intro/conclusion/headings) plus the abstract, plain
        composite ``prompt_version``. The orchestrator only calls this for papers with parsed
        text."""
        await self._run(ctx, ClassificationBasis.FULL_TEXT)

    async def run_from_abstract(self, ctx: AnalysisContext) -> None:
        """The U2 abstract path: the same template and taxonomy, but only title + abstract — no
        section text. Used by ``pdf_search`` right before parking a paper as ``needs_pdf`` and by
        the ``analyze`` step when it meets a parked paper (a reprocess backfills the type). The
        row's ``prompt_version`` gets the ``|basis=abstract`` part."""
        await self._run(ctx, ClassificationBasis.ABSTRACT)

    async def _run(self, ctx: AnalysisContext, basis: ClassificationBasis) -> None:
        session = ctx.session
        # --- load everything the prompt needs (plain SELECTs, no locks) -------------------
        paper = await load_paper(session, ctx.paper_id)
        sections = await load_sections(session, paper.id)
        abstract = paper_abstract(paper, sections)
        if basis is ClassificationBasis.ABSTRACT and len(abstract.strip()) < ABSTRACT_MIN_CHARS:
            # No abstract worth an LLM call: skip silently (no call, no row — the paper parks /
            # the reprocess simply has nothing to classify from).
            return
        types = await load_active_paper_types(session)
        if not types:
            raise LlmError(
                "classify_type: no active paper_types rows — seed the taxonomy before analyzing"
            )
        by_key = {t.key: t for t in types}
        if basis is ClassificationBasis.FULL_TEXT:
            intro_section = section_of_kind(sections, SectionKind.INTRO)
            conclusion_section = section_of_kind(sections, SectionKind.CONCLUSION)
            intro = truncate(
                intro_section.text if intro_section is not None else "", INTRO_MAX_CHARS
            )
            conclusion = truncate(
                conclusion_section.text if conclusion_section is not None else "",
                CONCLUSION_MAX_CHARS,
            )
            headings = [s.heading or s.kind.value for s in sections]
        else:
            # Abstract basis: same template and taxonomy, but no section text at all.
            intro = ""
            conclusion = ""
            headings = []
        messages, version = await render_task_prompt(
            self._prompts,
            LlmTask.CLASSIFY_TYPE,
            taxonomy_versions=paper_type_versions(types),
            paper_types=[
                {"key": t.key, "name": t.name, "description": t.description or ""} for t in types
            ],
            title=paper.title or "",
            abstract=abstract,
            intro=intro,
            conclusion=conclusion,
            headings=headings,
        )
        version = with_basis(version, basis)
        # --- the LLM call -------------------------------------------------------------------
        # The output model is built per call with the active keys as an enum, so a conforming
        # provider cannot return an unknown key at all.
        result = await ctx.llm.complete_structured(
            task=LlmTask.CLASSIFY_TYPE,
            messages=messages,
            output_model=classify_type_output_model([t.key for t in types]),
            prompt_version=version,
            paper_id=paper.id,
        )
        output = cast("_ClassifyTypeOutput", result.output)
        # Backstop for non-enforcing clients (or a poisoned cache entry): an unknown primary key
        # fails the item clearly; unknown secondary keys degrade gracefully and are dropped.
        if output.primary_type not in by_key:
            raise LlmError(
                f"classify_type: the model returned unknown primary paper type "
                f"{output.primary_type!r}; active keys are {sorted(by_key)}"
            )
        primary = by_key[output.primary_type]
        # Deduplicate secondary keys, keep the model's order, drop unknown ones, cap at two.
        secondary_ids = [
            by_key[k].id for k in dict.fromkeys(output.secondary_types) if k in by_key
        ][:2]
        # --- write (only now does the row get locked) ---------------------------------------
        row = await llm_classification(session, paper.id)
        if row is None:
            row = PaperClassification(paper_id=paper.id, source=ClassificationSource.LLM)
            session.add(row)
        row.primary_type_id = primary.id
        row.secondary_type_ids = secondary_ids
        row.confidence = output.confidence
        row.rationale = output.rationale
        row.model = result.usage.model
        row.prompt_version = version
        row.paper_type_version = primary.version
        row.stale = False
        # No explicit flush: the analyze step runs its sub-step loop under ``no_autoflush`` (see
        # pipeline/steps/analyze/__init__.py), and flushing here would emit the INSERT — whose FK
        # check locks the ``papers`` row FOR KEY SHARE — before the later sub-steps' LLM calls.
        # The row is flushed by the next autoflush (normal sessions), the step's final flush, or
        # the runner's commit; reads within the step use include_pending=True where needed.
