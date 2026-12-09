"""Review: prompt rendering against the shipped T17 templates on *real-shaped* data
(focus 3: StrictUndefined must not blow up on papers without abstract, sections without
headings, citations without a cited paper, dict-shaped S2 contexts, ...).

These run the real sub-steps with ``FakeLlmClient`` and the shipped templates and assert the
rendered prompts contain the expected content. No live network, no real LLM.
"""

import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus, SectionKind
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperClassification, PaperSection, PaperText, PaperType
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.extract_artifacts import ExtractArtifactsSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from paperz.schemas.llm_outputs import (
    ClassifyTypeOutput,
    ExtractArtifactsOutput,
    ExtractedArtifact,
    LlmArtifactKind,
    SectionNotes,
    SummarizeSectionNotesOutput,
)
from tests.test_steps_analyze import PROMPTS, make_reader, summarize_responder
from tests.test_steps_analyze_citations import citations_responder

pytestmark = pytest.mark.db


async def make_bare_paper(session: AsyncSession) -> Paper:
    """A parsed paper with no abstract anywhere, sections without headings, no chunks."""
    paper = Paper(
        title=None,  # real papers can lack a title until resolved
        doi=f"10.5555/review-{uuid.uuid4().hex[:8]}",
        abstract=None,
        status=PaperStatus.ANALYZING,
    )
    session.add(paper)
    await session.flush()
    session.add(PaperText(paper_id=paper.id, tei_storage_key="tei/x.xml"))
    for ordinal, (kind, text) in enumerate(
        [
            (SectionKind.INTRO, "We propose X."),
            (SectionKind.METHODS, "X is built on Y."),
            (SectionKind.DATA_AVAILABILITY, "Data at https://github.com/ours/repo and GSE123456."),
        ]
    ):
        session.add(
            PaperSection(paper_id=paper.id, ordinal=ordinal, kind=kind, heading=None, text=text)
        )
    await session.flush()
    return paper


def ctx_of(session: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


def user_content(llm: FakeLlmClient, task: LlmTask) -> str:
    calls = [c for c in llm.calls if c.task is task]
    assert calls, f"no call recorded for {task}"
    return calls[-1].messages[-1]["content"]


@pytest.mark.db
async def test_classify_type_renders_without_abstract_or_headings(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_bare_paper(db_session)
    llm = FakeLlmClient(
        responders={
            LlmTask.CLASSIFY_TYPE: lambda m, o: ClassifyTypeOutput(
                primary_type="method", secondary_types=[], confidence=0.5, rationale="r"
            )
        }
    )
    substep = ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader())
    await substep.run(ctx_of(db_session, paper.id, llm))  # must not raise UndefinedError
    content = user_content(llm, LlmTask.CLASSIFY_TYPE)
    assert "method" in content and "Abstract:" in content and "Section headings:" in content
    row = (
        await db_session.execute(
            select(PaperClassification).where(PaperClassification.paper_id == paper.id)
        )
    ).scalar_one()
    assert row.source.value == "llm"


@pytest.mark.db
async def test_summarize_renders_with_null_abstract_and_headless_sections(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_bare_paper(db_session)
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
    llm = FakeLlmClient(responders={LlmTask.SUMMARIZE: summarize_responder})
    substep = SummarizeSubstep(prompts=PROMPTS, settings_reader=make_reader())
    await substep.run(ctx_of(db_session, paper.id, llm))
    content = user_content(llm, LlmTask.SUMMARIZE)
    assert "Primary type: Method / tool / algorithm (method)" in content
    assert "Full text of the paper:" in content
    assert "## methods" in content  # headless section falls back to the kind


@pytest.mark.db
async def test_classify_citations_renders_unresolved_edge_and_dict_contexts(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_bare_paper(db_session)
    # One unresolved edge (cited_id NULL, raw_reference only) with the sprint-1 dict shape
    # of contexts carrying S2 intents, and one resolved edge with list contexts, no page.
    session = db_session
    raw_edge = Citation(
        citing_id=paper.id,
        cited_id=None,
        raw_reference="Doe et al., Some tool, 2020",
        contexts={"s2": {"contexts": ["We use the tool of Doe."], "intents": ["uses-method"]}},
        sources=["s2"],
    )
    cited = Paper(title="Cited A", doi=f"10.5555/cited-{uuid.uuid4().hex[:8]}")
    session.add(cited)
    await session.flush()
    resolved_edge = Citation(
        citing_id=paper.id,
        cited_id=cited.id,
        contexts=[{"sentence": "We compare to A.", "section_kind": "results", "page": None}],
        sources=["grobid"],
    )
    session.add(raw_edge)
    session.add(resolved_edge)
    await session.flush()
    llm = FakeLlmClient(
        responders={LlmTask.CLASSIFY_CITATIONS: citations_responder(types=("uses_method",))}
    )
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx_of(session, paper.id, llm))
    content = user_content(llm, LlmTask.CLASSIFY_CITATIONS)
    # The unresolved edge is in the batch with its raw reference and the S2 intent hint.
    assert "Doe et al., Some tool, 2020" in content
    assert "uses-method" in content
    assert "We compare to A." in content
    assert str(raw_edge.id) in content and str(resolved_edge.id) in content
    # Both edges got exactly one llm row each.
    from paperz.models.analysis import CitationClassification

    rows = (
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id.in_([raw_edge.id, resolved_edge.id])
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2


@pytest.mark.db
async def test_extract_artifacts_renders_with_no_sections_and_candidates(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_bare_paper(db_session)
    # A regex candidate whose url is NULL and label is a raw accession (T20 always sets url,
    # but the sub-step must not crash on the label-only shape either).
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

    def respond(messages: Any, output_model: type[BaseModel]) -> BaseModel:
        return ExtractArtifactsOutput(
            artifacts=[
                ExtractedArtifact(
                    reference="GSE123456",
                    kind=LlmArtifactKind.DATASET,
                    label="Our GEO dataset",
                    rationale="stated in the data availability section",
                )
            ]
        )

    llm = FakeLlmClient(responders={LlmTask.EXTRACT_ARTIFACTS: respond})
    substep = ExtractArtifactsSubstep()
    await substep.run(ctx_of(db_session, paper.id, llm))
    content = user_content(llm, LlmTask.EXTRACT_ARTIFACTS)
    assert "GSE123456 (accession)" in content
    assert "github.com/ours/repo" in content  # the availability section text is rendered
    artifacts = (
        (await db_session.execute(select(Artifact).where(Artifact.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(artifacts) == 1
    assert artifacts[0].source is SourceName.LLM_EXTRACTED
    assert artifacts[0].url == "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE123456"


@pytest.mark.db
async def test_map_reduce_renders_with_headless_sections_and_echoes_ordinals(
    db_session: AsyncSession,
) -> None:
    """A long paper (forced map-reduce) with heading-less sections must render the map template."""
    await ensure_defaults(db_session)
    paper = await make_bare_paper(db_session)
    # add big sections to force the map-reduce path with a tiny budget
    for ordinal in range(3, 8):
        db_session.add(
            PaperSection(
                paper_id=paper.id,
                ordinal=ordinal,
                kind=SectionKind.OTHER,
                heading=None,
                text="word " * 3000,
            )
        )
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

    def notes(messages: Any, output_model: type[BaseModel]) -> BaseModel:
        # echo the ordinals actually present in the prompt
        content = messages[-1]["content"]
        ordinals = [
            int(line.split("]")[0].split("[")[1])
            for line in content.splitlines()
            if line.startswith("### [")
        ]
        return SummarizeSectionNotesOutput(
            sections=[SectionNotes(ordinal=o, heading=f"s{o}", notes=["n"]) for o in ordinals]
        )

    llm = FakeLlmClient(
        responders={LlmTask.SUMMARIZE: summarize_responder, LlmTask.SUMMARIZE_SECTION_NOTES: notes}
    )
    substep = SummarizeSubstep(prompts=PROMPTS, settings_reader=make_reader(), max_input_tokens=500)
    await substep.run(ctx_of(db_session, paper.id, llm))
    map_calls = [c for c in llm.calls if c.task is LlmTask.SUMMARIZE_SECTION_NOTES]
    assert map_calls, "expected the map-reduce path"
    for call in map_calls:
        content = call.messages[-1]["content"]
        assert "### [" in content  # ordinal echoed per section
    reduce_calls = [c for c in llm.calls if c.task is LlmTask.SUMMARIZE]
    assert len(reduce_calls) == 1
    assert "Per-section notes from the first (map) pass:" in reduce_calls[0].messages[-1]["content"]
