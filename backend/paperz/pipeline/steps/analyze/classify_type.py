"""The ``classify_type`` analysis sub-step (design §6.5a; planning T21a).

Input (per T17's ``classify_type`` template): the active ``paper_types`` rows (``{key, name,
description}``), the title, the abstract (``papers.abstract``, else the parsed abstract section),
the introduction and conclusion sections truncated, and the section headings. Output
(:class:`~paperz.schemas.llm_outputs.ClassifyTypeOutput`): ``primary_type``, ``secondary_types``,
``confidence``, ``rationale`` — the type keys are validated against the active taxonomy here (the
output model cannot, admins can add types).

Storage: the ``llm`` row of ``paper_classifications`` is upserted in place (unique per
``(paper_id, source)``); the ``human`` row is **never** touched — when a human override exists it
stays the effective type and the LLM answer is stored next to it as the suggestion (design §3).
The row records the model, the composite ``prompt_version``, the version of the chosen primary
``paper_types`` row and ``stale = false``, which is exactly what :meth:`is_current` checks.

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
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
from paperz.schemas.llm_outputs import classify_type_output_model

__all__ = ["ClassifyTypeSubstep"]

#: Truncation of the intro / conclusion sent to the model (approximate token caps, so the prompt
#: stays small next to the abstract).
INTRO_MAX_CHARS = 6000
CONCLUSION_MAX_CHARS = 3000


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
        ``prompt_version``) and the still-active version of its primary type."""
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
        )
        return states[0].current

    async def run(self, ctx: AnalysisContext) -> None:
        session = ctx.session
        # --- load everything the prompt needs (plain SELECTs, no locks) -------------------
        paper = await load_paper(session, ctx.paper_id)
        sections = await load_sections(session, paper.id)
        types = await load_active_paper_types(session)
        if not types:
            raise LlmError(
                "classify_type: no active paper_types rows — seed the taxonomy before analyzing"
            )
        by_key = {t.key: t for t in types}
        intro_section = section_of_kind(sections, SectionKind.INTRO)
        conclusion_section = section_of_kind(sections, SectionKind.CONCLUSION)
        messages, version = await render_task_prompt(
            self._prompts,
            LlmTask.CLASSIFY_TYPE,
            taxonomy_versions=paper_type_versions(types),
            paper_types=[
                {"key": t.key, "name": t.name, "description": t.description or ""} for t in types
            ],
            title=paper.title or "",
            abstract=paper_abstract(paper, sections),
            intro=truncate(
                intro_section.text if intro_section is not None else "", INTRO_MAX_CHARS
            ),
            conclusion=truncate(
                conclusion_section.text if conclusion_section is not None else "",
                CONCLUSION_MAX_CHARS,
            ),
            headings=[s.heading or s.kind.value for s in sections],
        )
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
        await session.flush()
