"""Review: summarize map-reduce token budgeting (focus 4) and the paper_texts-without-sections
case.

- The map-step group cap must be bounded by the model's usable context (the full-text budget);
  today it is a fixed 32k tokens, so with a small-context model configured for ``summarize`` a
  map call can exceed the model's context window and fail permanently (LlmError -> item failed).
- ``group_sections`` unit behavior (single oversized section forms its own group).
- A paper with a ``paper_texts`` row but zero ``paper_sections`` (reachable via T20 when GROBID
  returns no body) currently makes the whole analyze step fail with LlmError instead of being
  skipped like unparsed papers.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus, SectionKind
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperClassification, PaperSection, PaperText, PaperType
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.common import approx_tokens
from paperz.pipeline.steps.analyze.summarize import (
    SummarizeSubstep,
    full_text_budget_tokens,
    group_sections,
)
from paperz.schemas.llm_outputs import SectionNotes, SummarizeSectionNotesOutput
from tests.test_steps_analyze import (
    PROMPTS,
    make_ctx,
    make_llm,
    make_paper,
    make_reader,
    summarize_responder,
)

pytestmark = pytest.mark.db


def ctx_of(session: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


def test_group_sections_single_oversized_section_forms_own_group() -> None:
    sections = [
        PaperSection(
            paper_id=uuid.uuid4(),
            ordinal=i,
            kind=SectionKind.OTHER,
            heading=None,
            text="x" * 4 * size,
        )
        for i, size in enumerate([100, 4_000, 100, 10_000])
    ]
    groups = group_sections(sections, group_token_cap=5_000)
    # greedy: the first three fit together (4200 <= 5000); the 10k-token section exceeds the
    # cap alone and forms its own group (never merged with another section, never dropped)
    assert [[s.ordinal for s in g] for g in groups] == [[0, 1, 2], [3]]
    big = [
        PaperSection(
            paper_id=uuid.uuid4(),
            ordinal=0,
            kind=SectionKind.OTHER,
            heading=None,
            text="x" * 4 * 20_000,
        )
    ]
    assert [[s.ordinal for s in g] for g in group_sections(big, 5_000)] == [[0]]


def test_full_text_budget_for_mistral_large_4() -> None:
    # mistral-large-4 has a 1M input window in LiteLLM's table; budget = window - 16k margin.
    assert full_text_budget_tokens("mistral/mistral-large-4") == 1_048_576 - 16_000
    # unknown models fall back to 256k - margin, floored at 8k
    assert full_text_budget_tokens("unknown-model-xyz") == 256_000 - 16_000


@pytest.mark.db
async def test_map_group_tokens_bounded_by_model_budget(db_session: AsyncSession) -> None:
    """With a small usable context (constructor override simulates a small-context model), every
    map call must fit the budget; today the fixed 32k group cap lets one group exceed it."""
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    sections = []
    for ordinal in range(4):
        section = PaperSection(
            paper_id=paper.id,
            ordinal=ordinal,
            kind=SectionKind.OTHER,
            heading=f"S{ordinal}",
            text="w " * 2_000,  # ~1000 tokens each
        )
        db_session.add(section)
        sections.append(section)
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key="tei/x.xml"))
    method = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    db_session.add(
        PaperClassification(
            paper_id=paper.id, primary_type_id=method.id, source=ClassificationSource.LLM
        )
    )
    await db_session.flush()

    budget = 1_000  # tokens; full text is ~4000 tokens -> map-reduce path

    def notes(messages: Any, output_model: Any) -> SummarizeSectionNotesOutput:
        content = messages[-1]["content"]
        ordinals = [
            int(line.split("]")[0].split("[")[1])
            for line in content.splitlines()
            if line.startswith("### [")
        ]
        return SummarizeSectionNotesOutput(
            sections=[SectionNotes(ordinal=o, heading=f"S{o}", notes=["n"]) for o in ordinals]
        )

    llm = FakeLlmClient(
        responders={LlmTask.SUMMARIZE: summarize_responder, LlmTask.SUMMARIZE_SECTION_NOTES: notes}
    )
    substep = SummarizeSubstep(
        prompts=PROMPTS, settings_reader=make_reader(), max_input_tokens=budget
    )
    await substep.run(ctx_of(db_session, paper.id, llm))
    map_calls = [c for c in llm.calls if c.task is LlmTask.SUMMARIZE_SECTION_NOTES]
    assert map_calls, "expected the map-reduce path"
    for call in map_calls:
        sent = approx_tokens(call.messages[-1]["content"])
        assert sent <= budget, (
            f"a map call carried ~{sent} tokens but the model's full-text budget is {budget}: "
            "the fixed 32k group cap is not derived from the model context, so a small-context "
            "model configured for summarize gets prompts over its window (permanent LlmError)"
        )


@pytest.mark.db
async def test_paper_texts_without_sections_is_skipped_like_an_unparsed_paper(
    db_session: AsyncSession,
) -> None:
    """T20 can write a ``paper_texts`` row with zero sections (GROBID returned no body). Analysis
    needs text, so the orchestrator skips such a paper (proceed, no LLM calls, no rows) exactly
    like an unparsed paper, instead of failing the item with LlmError after MAX_ATTEMPTS."""
    await ensure_defaults(db_session)
    paper = await make_paper(db_session, status=PaperStatus.ANALYZING)
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key="tei/x.xml"))
    await db_session.flush()  # paper_texts but NO paper_sections
    llm = make_llm()
    step = AnalyzeStep(llm=llm, prompts=PROMPTS, settings_reader=make_reader())
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    assert llm.calls == [] and llm.embedded == []
    from paperz.models.analysis import PaperClassification, Summary

    assert (
        await db_session.execute(
            select(PaperClassification).where(PaperClassification.paper_id == paper.id)
        )
    ).scalar_one_or_none() is None
    assert (
        await db_session.execute(select(Summary).where(Summary.paper_id == paper.id))
    ).scalar_one_or_none() is None
