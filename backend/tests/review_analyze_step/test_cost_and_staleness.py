"""Review: cost per paper (focus 10), effective-type logic (focus 1), and the interaction with
``paperz.admin.staleness`` (focus 2).
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.staleness import stale_paper_ids
from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import CitationClassification, PaperClassification
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.schemas.llm_outputs import LlmArtifactKind
from tests.test_steps_analyze import (
    PROMPTS,
    make_ctx,
    make_llm,
    make_paper,
    make_reader,
    seed_parsed,
)
from tests.test_steps_analyze_artifacts import artifacts_responder
from tests.test_steps_analyze_citations import citations_responder, make_citation, make_context

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


def ctx_of(session: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


@pytest.mark.db
async def test_llm_call_count_for_a_40_reference_paper(db_session: AsyncSession) -> None:
    """Focus 10: a typical 40-reference paper with contexts on every edge costs
    1 classify_type + 1 summarize + 1 label_paper + ceil(40/20)=2 classify_citations
    + 1 extract_artifacts (+3 embed calls: the label candidate ranking, the paper text and the
    chunk texts) = 6 chat calls + 3 embed calls, no retries."""
    paper = await make_paper(db_session, status=PaperStatus.ANALYZING)
    sections = await seed_parsed(db_session, paper)
    for _ in range(40):
        await make_citation(db_session, paper, contexts=[make_context("We cite A here.")])
    from paperz.contracts.domain import SectionKind
    from paperz.models.analysis import Chunk, PaperSection

    db_session.add(
        Chunk(paper_id=paper.id, section_id=sections[2].id, ordinal=0, text="chunk text")
    )

    db_session.add(
        PaperSection(
            paper_id=paper.id,
            ordinal=99,
            kind=SectionKind.DATA_AVAILABILITY,
            heading="Data availability",
            text="Data at GSE123456.",
        )
    )
    from paperz.contracts.domain import ArtifactKind, SourceName
    from paperz.models.papers import Artifact

    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.DATASET,
            url=None,
            label="GSE123456",
            source=SourceName.REGEX_EXTRACTED,
        )
    )
    await db_session.flush()

    llm = make_llm(
        {
            LlmTask.CLASSIFY_CITATIONS: citations_responder(),
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"GSE123456": (LlmArtifactKind.DATASET, "ds")}
            ),
        }
    )
    step = AnalyzeStep(llm=llm, prompts=PROMPTS, settings_reader=make_reader())
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"

    chat = [c.task for c in llm.calls]
    assert chat.count(LlmTask.CLASSIFY_TYPE) == 1
    assert chat.count(LlmTask.SUMMARIZE) == 1
    assert chat.count(LlmTask.LABEL_PAPER) == 1  # one labelling per paper (0022)
    assert chat.count(LlmTask.CLASSIFY_CITATIONS) == 2  # 40 edges / EDGES_PER_CALL=20
    assert chat.count(LlmTask.EXTRACT_ARTIFACTS) == 1
    # 3 embed() client calls: the label candidate ranking, the paper text, the chunk texts.
    assert len(llm.embedded) == 3
    assert len(llm.calls) == 6  # total structured chat calls

    # Second run: everything current -> zero LLM calls.
    llm2 = make_llm(
        {
            LlmTask.CLASSIFY_CITATIONS: citations_responder(),
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"GSE123456": (LlmArtifactKind.DATASET, "ds")}
            ),
        }
    )
    step2 = AnalyzeStep(llm=llm2, prompts=PROMPTS, settings_reader=make_reader())
    await step2.run(make_ctx(db_session, paper.id))
    assert llm2.calls == [] and llm2.embedded == []


@pytest.mark.db
async def test_human_override_drives_citation_prompt_and_never_touched(
    db_session: AsyncSession,
) -> None:
    """Focus 1: B's *effective* (human) type is what classify_citations renders, and the human
    paper_classifications row is never modified by a run."""
    from paperz.models.analysis import PaperType

    paper = await make_paper(db_session)
    await make_citation(db_session, paper, contexts=[make_context("ctx")])
    method = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    observation = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "observation", PaperType.active.is_(True))
        )
    ).scalar_one()
    llm_row = PaperClassification(
        paper_id=paper.id,
        primary_type_id=method.id,
        source=ClassificationSource.LLM,
        model="mistral/mistral-large-4",
        prompt_version="x",
        paper_type_version=1,
    )
    human_row = PaperClassification(
        paper_id=paper.id,
        primary_type_id=observation.id,
        source=ClassificationSource.HUMAN,
        confidence=1.0,
        rationale="human says observation",
    )
    db_session.add(llm_row)
    db_session.add(human_row)
    await db_session.flush()
    human_updated_before = human_row.updated_at

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx_of(db_session, paper.id, llm))

    content = [c for c in llm.calls if c.task is LlmTask.CLASSIFY_CITATIONS][-1].messages[-1][
        "content"
    ]
    assert "B's type: observation" in content  # human row wins over the llm row
    await db_session.refresh(human_row)
    assert human_row.primary_type_id == observation.id
    assert human_row.rationale == "human says observation"
    assert human_row.updated_at == human_updated_before  # never touched
    # The llm classification row also still exists (side by side).
    rows = (
        (
            await db_session.execute(
                select(PaperClassification).where(PaperClassification.paper_id == paper.id)
            )
        )
        .scalars()
        .all()
    )
    assert {r.source for r in rows} == {ClassificationSource.LLM, ClassificationSource.HUMAN}


@pytest.mark.db
async def test_stale_paper_ids_includes_citation_classifications(db_session: AsyncSession) -> None:
    """Focus 2 interaction with paperz.admin.staleness: ``stale_paper_ids`` documents 'papers
    that have at least one stale analysis output (any table)' but only queries
    paper_classifications and summaries — a paper whose only stale output is a
    citation_classifications row is missing from the stale reprocess filter."""
    paper = await make_paper(db_session)
    citation = await make_citation(db_session, paper, contexts=[make_context("ctx")])
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    await ClassifyCitationsSubstep().run(ctx_of(db_session, paper.id, llm))
    rows = (
        (
            await db_session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == citation.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert rows
    from sqlalchemy import update

    await db_session.execute(
        update(CitationClassification)
        .where(CitationClassification.citation_id == citation.id)
        .values(stale=True)
    )
    await db_session.flush()
    assert paper.id in await stale_paper_ids(db_session), (
        "stale_paper_ids documents 'any table' but does not query citation_classifications: a "
        "paper whose only stale output is a citation row is missing from the stale filter"
    )


@pytest.mark.db
async def test_summary_not_current_after_human_override_of_same_type(
    db_session: AsyncSession,
) -> None:
    """Focus 1/2: a human override written AFTER the summary (even with the same primary type)
    makes the summary outdated — the timestamp rule — so it is re-summarized."""
    from paperz.pipeline.steps.analyze.common import effective_classification
    from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep

    paper = await make_paper(db_session, status=PaperStatus.ANALYZING)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    substep = SummarizeSubstep(prompts=PROMPTS, settings_reader=make_reader())
    ctx = ctx_of(db_session, paper.id, llm)
    # First classify so summarize has an effective type.
    from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep

    await ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()).run(ctx)
    await substep.run(ctx)
    assert await substep.is_current(ctx) is True

    # Human override with the SAME primary type, in a "later" transaction.
    effective = await effective_classification(db_session, paper.id)
    assert effective is not None
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=effective.primary_type_id,
            source=ClassificationSource.HUMAN,
        )
    )
    await db_session.flush()
    # Simulate the override being written in a LATER transaction (Postgres now() is the
    # transaction start, and this test runs in one transaction, so push updated_at forward).
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update as _update

    await db_session.execute(
        _update(PaperClassification)
        .where(
            PaperClassification.paper_id == paper.id,
            PaperClassification.source == ClassificationSource.HUMAN,
        )
        .values(updated_at=datetime.now(UTC) + timedelta(hours=1))
    )
    await db_session.flush()
    assert await substep.is_current(ctx) is False, (
        "a human override written after the summary must make it outdated"
    )
