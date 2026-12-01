"""The ``summarize`` analysis sub-step (design §6.5b; planning T21a).

The summary is **type-directed**: the output model is built dynamically from the effective
primary type's ``summary_schema`` plus the secondary types' ``secondary_fields``
(:func:`paperz.schemas.llm_outputs.summarize_output_model` over
:func:`~paperz.pipeline.steps.analyze.common.merged_summary_schema`), and the prompt carries the
type's ``summary_instructions``, the merged schema as JSON and the secondary-field list (T17's
``summarize`` template variables).

The **effective** classification (human row if present, else the LLM row) decides the type, so a
human override re-summarizes the paper with the human type while the LLM suggestion stays stored.

Input size: the full text (all sections, headed) goes into one ``summarize`` call when its
approximate token count fits the budget — the model's context window minus a margin, with a
constructor override for tests. Longer papers use **map-reduce**: sections are grouped into
token-capped groups, each group gets one ``summarize_section_notes`` call (T17's map template,
``SummarizeSectionNotesOutput``), and the final ``summarize`` call is rendered with
``section_notes`` instead of ``full_text``.

Storage: a **new** ``summaries`` row with ``version = previous + 1`` (the UI reads the highest
version), ``content`` = the schema-shaped fields plus ``contributions``, ``tldr`` in its own
column, plus model / ``prompt_version`` / ``paper_type_version`` / ``stale = false``.

**Version recording (T37):** the ``summarize`` prompt renders only the paper's own types — the
effective primary type's ``summary_instructions`` / ``summary_schema`` plus the secondary types'
``secondary_fields`` — never the rest of the taxonomy. The composite ``prompt_version`` therefore
records **only those entries** (``paper_types:<primary key>@v<n>`` and one per secondary key,
resolved to the *active* row of each key), so an edit to any other type does not make the summary
stale. The currency rule compares exactly these relevant entries against the active versions and
accepts the old whole-taxonomy strings too (see
:mod:`paperz.pipeline.steps.analyze.currency`).

The sub-step never writes ``papers``: because the paper embedding is computed from the tldr, the
embed sub-step compares ``papers.embedding_summary_version`` with the latest summary's version
and re-embeds when they diverge (see :mod:`paperz.pipeline.steps.analyze.embed`).
"""

from collections.abc import Mapping, Sequence
from typing import Any, Protocol, cast

import litellm
from sqlalchemy import select

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmError, PromptRepo
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import PaperSection, PaperType, Summary
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.common import (
    APPROX_CHARS_PER_TOKEN,
    approx_tokens,
    current_model,
    current_prompt_version,
    dumps_schema,
    effective_classification,
    full_text_of_sections,
    latest_summary,
    load_active_paper_types,
    load_paper,
    load_sections,
    merged_summary_schema,
    paper_abstract,
    paper_type_versions,
    render_task_prompt,
    secondary_field_vars,
)
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
from paperz.schemas.llm_outputs import (
    SummarizeSectionNotesOutput,
    summarize_output_model,
)

__all__ = [
    "CONTEXT_MARGIN_TOKENS",
    "DEFAULT_MODEL_CONTEXT_TOKENS",
    "DEFAULT_SECTION_GROUP_TOKENS",
    "MAX_NOTES_PER_SECTION",
    "MIN_FULL_TEXT_BUDGET_TOKENS",
    "SummarizeSubstep",
    "full_text_budget_tokens",
    "group_sections",
    "model_context_tokens",
    "split_oversized_sections",
]

#: Notes per section the map step is asked for (T17's ``max_notes_per_section`` variable).
MAX_NOTES_PER_SECTION = 8

#: Margin subtracted from the model's context window to get the full-text budget (system prompt,
#: schema, output tokens, estimate error).
CONTEXT_MARGIN_TOKENS = 16_000

#: Floor for the full-text budget, so a tiny/unknown context window still allows small papers.
MIN_FULL_TEXT_BUDGET_TOKENS = 8_000

#: Fallback context window when LiteLLM does not know the model.
DEFAULT_MODEL_CONTEXT_TOKENS = 256_000

#: Token cap per ``summarize_section_notes`` (map) call in the map-reduce path: sections are
#: greedily grouped up to this size — but never above the model's usable budget (see
#: :func:`full_text_budget_tokens`), so a small-context model configured for ``summarize`` never
#: gets a map call over its window.
DEFAULT_SECTION_GROUP_TOKENS = 32_000

#: Tokens reserved for the fixed parts of a map prompt (template, title, abstract, per-section
#: headers) when deriving the group cap from the model budget, so the rendered prompt — not just
#: the section texts — fits the budget.
MAP_PROMPT_MARGIN_TOKENS = 128


def model_context_tokens(model: str) -> int:
    """The model's input context window from LiteLLM's bundled table (never fetched at runtime),
    falling back to :data:`DEFAULT_MODEL_CONTEXT_TOKENS` for unknown models."""
    try:
        info = litellm.get_model_info(model)
    except Exception:
        return DEFAULT_MODEL_CONTEXT_TOKENS
    value = info.get("max_input_tokens") or info.get("max_tokens")
    try:
        return int(value) if value else DEFAULT_MODEL_CONTEXT_TOKENS
    except (TypeError, ValueError):
        return DEFAULT_MODEL_CONTEXT_TOKENS


def full_text_budget_tokens(model: str, override: int | None = None) -> int:
    """The full-text token budget for ``summarize`` on ``model``: the context window minus
    :data:`CONTEXT_MARGIN_TOKENS`, floored at :data:`MIN_FULL_TEXT_BUDGET_TOKENS`. ``override``
    (the constructor argument) wins — tests use it to force the map-reduce path."""
    if override is not None:
        return max(1, override)
    return max(MIN_FULL_TEXT_BUDGET_TOKENS, model_context_tokens(model) - CONTEXT_MARGIN_TOKENS)


def group_sections(
    sections: Sequence[PaperSection], group_token_cap: int
) -> list[list[PaperSection]]:
    """Greedy grouping of sections into map-step calls of at most ``group_token_cap`` approximate
    tokens; a single section larger than the cap forms its own group (the map path splits such a
    section into pieces first, so a group always fits the model budget)."""
    groups: list[list[PaperSection]] = []
    current: list[PaperSection] = []
    current_tokens = 0
    for section in sections:
        tokens = approx_tokens(section.text)
        if current and current_tokens + tokens > group_token_cap:
            groups.append(current)
            current, current_tokens = [], 0
        current.append(section)
        current_tokens += tokens
    if current:
        groups.append(current)
    return groups


def split_oversized_sections(
    sections: Sequence[PaperSection], piece_token_cap: int
) -> list[PaperSection]:
    """Split sections larger than ``piece_token_cap`` approximate tokens into transient
    ``PaperSection`` pieces (same ordinal/heading/kind, consecutive text slices), so every map
    prompt fits a small-context model. Sections that fit are passed through unchanged."""
    max_chars = max(APPROX_CHARS_PER_TOKEN, piece_token_cap * APPROX_CHARS_PER_TOKEN)
    pieces: list[PaperSection] = []
    for section in sections:
        if approx_tokens(section.text) <= piece_token_cap:
            pieces.append(section)
            continue
        for start in range(0, len(section.text), max_chars):
            pieces.append(
                PaperSection(
                    paper_id=section.paper_id,
                    ordinal=section.ordinal,
                    kind=section.kind,
                    heading=section.heading,
                    text=section.text[start : start + max_chars],
                )
            )
    return pieces


class _SummarizeOutput(Protocol):
    """The shape of the dynamically built ``summarize`` output model (see
    :func:`paperz.schemas.llm_outputs.summarize_output_model`)."""

    tldr: str
    contributions: list[str]
    fields: Any


class SummarizeSubstep:
    """Writes the paper's type-directed summary (new ``summaries`` version)."""

    name = AnalysisSubstepName.SUMMARIZE

    def __init__(
        self,
        *,
        prompts: PromptRepo,
        settings_reader: SettingsReader,
        max_input_tokens: int | None = None,
        section_group_tokens: int = DEFAULT_SECTION_GROUP_TOKENS,
    ) -> None:
        self._prompts = prompts
        self._settings_reader = settings_reader
        self._max_input_tokens = max_input_tokens
        self._section_group_tokens = max(1, section_group_tokens)

    async def _prompt_version(
        self, task: LlmTask, taxonomy_versions: Mapping[str, int] | None
    ) -> str:
        """The current composite ``prompt_version`` of ``task`` via the injected ``PromptRepo``."""
        return await current_prompt_version(self._prompts, task, taxonomy_versions)

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """Delegates to the shared currency rule (:mod:`paperz.pipeline.steps.analyze.currency`)
        — the single implementation of "is this output current", which the API's per-output
        staleness markers also read. Current when the newest summary is not stale, was produced
        with the current model and the active template plus the versions of the paper's own
        primary/secondary types (the relevant entries of the composite ``prompt_version``, T37 —
        not the whole taxonomy), was written for the
        current **effective** classification (the human row counts), and does not predate that
        classification."""
        states = await analysis_output_staleness(
            ctx.session,
            ctx.paper_id,
            substeps=(AnalysisSubstepName.SUMMARIZE,),
            models={
                LlmTask.SUMMARIZE: await current_model(self._settings_reader, LlmTask.SUMMARIZE)
            },
            prompt_version_for=self._prompt_version,
            include_pending=True,
        )
        return states[0].current

    async def _load_inputs(
        self, ctx: AnalysisContext
    ) -> tuple[Paper, list[PaperSection], PaperType, list[PaperType], dict[str, Any]]:
        """Load the paper, its sections and the effective type rows, and build the template
        variables shared by both paths (everything except the text/notes).

        The classification's type rows are resolved to the **active** row of the same key (T37):
        when a type was edited after the classification, the summary is built with the current
        type definition and records its version — which is also what the currency rule expects."""
        session = ctx.session
        paper = await load_paper(session, ctx.paper_id)
        sections = await load_sections(session, paper.id)
        if not sections:
            raise LlmError(
                f"summarize: paper {paper.id} has a paper_texts row but no paper_sections"
            )
        # include_pending: classify_type staged its row without flushing (the step loop runs
        # under no_autoflush so no papers row lock is held across LLM calls).
        effective = await effective_classification(session, paper.id, include_pending=True)
        if effective is None:
            raise LlmError(
                f"summarize: paper {paper.id} has no classification; classify_type must run first"
            )
        active_by_key = {t.key: t for t in await load_active_paper_types(session)}
        ref_primary = await session.get(PaperType, effective.primary_type_id)
        if ref_primary is None:
            raise LlmError(
                f"summarize: classification of paper {paper.id} references missing "
                f"paper_type {effective.primary_type_id}"
            )
        primary = active_by_key.get(ref_primary.key, ref_primary)
        secondary_ids = effective.secondary_type_ids or []
        secondary_rows = (
            (await session.execute(select(PaperType).where(PaperType.id.in_(secondary_ids))))
            .scalars()
            .all()
        )
        by_id = {row.id: row for row in secondary_rows}
        secondaries = list(
            dict.fromkeys(
                active_by_key.get(by_id[type_id].key, by_id[type_id])
                for type_id in secondary_ids
                if type_id in by_id
            )
        )
        schema = merged_summary_schema(primary, secondaries)
        variables: dict[str, Any] = {
            "title": paper.title or "",
            "abstract": paper_abstract(paper, sections),
            "primary_type": {
                "key": primary.key,
                "name": primary.name,
                "description": primary.description or "",
            },
            "summary_instructions": primary.summary_instructions or "",
            "summary_schema_json": dumps_schema(schema),
            "secondary_fields": secondary_field_vars(secondaries),
        }
        return paper, sections, primary, secondaries, variables

    async def _summarize_full_text(
        self,
        ctx: AnalysisContext,
        variables: dict[str, Any],
        full_text: str,
        schema: dict[str, Any],
        type_versions: Mapping[str, int],
    ) -> tuple[Any, str, str]:
        """The one-pass path: the whole text in one ``summarize`` call. ``type_versions`` are
        the paper's own type entries (T37) recorded in the composite ``prompt_version``."""
        messages, version = await render_task_prompt(
            self._prompts,
            LlmTask.SUMMARIZE,
            taxonomy_versions=type_versions,
            **variables,
            full_text=full_text,
            section_notes=[],
        )
        result = await ctx.llm.complete_structured(
            task=LlmTask.SUMMARIZE,
            messages=messages,
            output_model=summarize_output_model(schema),
            prompt_version=version,
            paper_id=ctx.paper_id,
        )
        return result.output, result.usage.model, version

    async def _summarize_map_reduce(
        self,
        ctx: AnalysisContext,
        variables: dict[str, Any],
        sections: list[PaperSection],
        schema: dict[str, Any],
        budget: int,
        type_versions: Mapping[str, int],
    ) -> tuple[Any, str, str]:
        """The map-reduce path: one ``summarize_section_notes`` call per section group, then the
        final ``summarize`` call over the collected per-section notes.

        The group cap is derived from the model budget (``min(section_group_tokens, budget -
        margin)``) and oversized sections are split first, so every rendered map prompt fits the
        model's usable context even when a small-context model is configured for ``summarize``.
        ``type_versions`` are the paper's own type entries (T37) recorded in the final call's
        composite ``prompt_version``."""
        notes_by_ordinal: dict[int, list[str]] = {}
        group_cap = min(self._section_group_tokens, max(1, budget - MAP_PROMPT_MARGIN_TOKENS))
        pieces = split_oversized_sections(sections, group_cap)
        for group in group_sections(pieces, group_cap):
            group_ordinals = {s.ordinal for s in group}
            messages, version = await render_task_prompt(
                self._prompts,
                LlmTask.SUMMARIZE_SECTION_NOTES,
                title=variables["title"],
                abstract=variables["abstract"],
                max_notes_per_section=MAX_NOTES_PER_SECTION,
                sections=[
                    {
                        "ordinal": s.ordinal,
                        "heading": s.heading or s.kind.value,
                        "kind": s.kind.value,
                        "text": s.text,
                    }
                    for s in group
                ],
            )
            notes_result = await ctx.llm.complete_structured(
                task=LlmTask.SUMMARIZE_SECTION_NOTES,
                messages=messages,
                output_model=SummarizeSectionNotesOutput,
                prompt_version=version,
                paper_id=ctx.paper_id,
            )
            for entry in notes_result.output.sections:
                if entry.ordinal in group_ordinals:
                    # A split section echoes its ordinal once per piece: merge the notes.
                    notes_by_ordinal.setdefault(entry.ordinal, []).extend(entry.notes)
        notes_payload = [
            {
                "heading": s.heading or s.kind.value,
                "notes": notes_by_ordinal.get(s.ordinal, []),
            }
            for s in sections
        ]
        messages, version = await render_task_prompt(
            self._prompts,
            LlmTask.SUMMARIZE,
            taxonomy_versions=type_versions,
            **variables,
            full_text="",
            section_notes=notes_payload,
        )
        result = await ctx.llm.complete_structured(
            task=LlmTask.SUMMARIZE,
            messages=messages,
            output_model=summarize_output_model(schema),
            prompt_version=version,
            paper_id=ctx.paper_id,
        )
        return result.output, result.usage.model, version

    async def run(self, ctx: AnalysisContext) -> None:
        session = ctx.session
        paper, sections, primary, _secondaries, variables = await self._load_inputs(ctx)
        schema = merged_summary_schema(primary, _secondaries)
        # T37: the composite prompt_version records only the paper's own type entries (the
        # primary's plus one per secondary), because the prompt renders nothing else of the
        # taxonomy — an edit to any other type must not make this summary stale.
        type_versions = paper_type_versions([primary, *_secondaries])
        model = await current_model(self._settings_reader, LlmTask.SUMMARIZE)
        budget = full_text_budget_tokens(model, self._max_input_tokens)
        full_text = full_text_of_sections(sections)
        if approx_tokens(full_text) <= budget:
            output, used_model, version = await self._summarize_full_text(
                ctx, variables, full_text, schema, type_versions
            )
        else:
            output, used_model, version = await self._summarize_map_reduce(
                ctx, variables, sections, schema, budget, type_versions
            )
        summary_output = cast("_SummarizeOutput", output)
        content: dict[str, Any] = {
            **cast("dict[str, Any]", summary_output.fields.model_dump(mode="json")),
            "contributions": list(summary_output.contributions),
        }
        latest = await latest_summary(session, paper.id, include_pending=True)
        version_number = (latest.version if latest is not None else 0) + 1
        session.add(
            Summary(
                paper_id=paper.id,
                version=version_number,
                primary_type_id=primary.id,
                content=content,
                tldr=summary_output.tldr,
                model=used_model,
                prompt_version=version,
                paper_type_version=primary.version,
                stale=False,
            )
        )
        # Note: this sub-step deliberately does NOT touch ``papers`` (the paper embedding is
        # derived from the tldr). The embed sub-step — the last one — records
        # ``papers.embedding_summary_version`` when it embeds, so a new tldr makes the embedding
        # outdated without holding the ``papers`` row lock across the later sub-steps' LLM calls.
        # No explicit flush here either: the INSERT's FK check would lock the ``papers`` row FOR
        # KEY SHARE before the later sub-steps' (label, ...) LLM calls (the step loop runs under
        # ``no_autoflush``); the row is flushed by the step's final flush or the runner's commit,
        # and same-step reads use include_pending=True.
