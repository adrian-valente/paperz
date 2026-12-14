"""Runner and wiring tests for the ``analyze`` step (T21a + ).

- Through the **real runner** (dispatcher claim + ``Pipeline``): a working fake LLM runs the
 whole analyze step — all five sub-steps of ``ANALYSIS_ORDER`` — inside the runner-owned
 transaction (the step never commits) and the item completes; an ``LlmUnavailable`` defers the
 item (back to ``queued``, no attempt consumed, step rolled back) exactly like a source outage.
- ``build_steps`` wiring: ``parse`` is :class:`ParseStep` when a GROBID client is available
 and ``analyze`` is the orchestrator when an LLM client is available (both built from the
 registry's sessionmaker in production and closed by ``StepRegistry.aclose``); with injected
 source collaborators and no ``grobid``/``llm``, both stay ``NoopStep`` (tests that do not
 exercise parsing/analysis).
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    LlmTask,
    PaperStatus,
    QueueItemState,
    SectionKind,
    SourceName,
)
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakeLlmClient,
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
)
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import (
    CitationClassification,
    PaperClassification,
    PaperSection,
    Summary,
)
from paperz.models.papers import Artifact, Citation
from paperz.pipeline.base import NoopStep, Pipeline
from paperz.pipeline.steps import ParseStep, build_steps
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.common import latest_summary, llm_classification
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.fakes import fake_steps
from paperz.schemas.llm_outputs import LlmArtifactKind
from tests.test_queue_support import TEST_POLL, get_item, get_paper, make_item, make_paper
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_steps_analyze import PROMPTS, make_llm, make_reader, seed_parsed
from tests.test_steps_analyze_artifacts import artifacts_responder
from tests.test_steps_analyze_citations import citations_responder, make_context

pytestmark = pytest.mark.db

#: The chat tasks of ANALYSIS_ORDER in order (embed returns vectors, no chat call).
CHAT_TASKS_IN_ORDER = [
    LlmTask.CLASSIFY_TYPE,
    LlmTask.SUMMARIZE,
    LlmTask.LABEL_PAPER,
    LlmTask.CLASSIFY_CITATIONS,
    LlmTask.EXTRACT_ARTIFACTS,
]


async def claim_and_run(
    db_sm: async_sessionmaker[AsyncSession], pipeline: Pipeline
) -> QueueItemState:
    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return await dispatcher.process_claimed(item_id)


def analyze_pipeline(llm: FakeLlmClient) -> Pipeline:
    analyze = AnalyzeStep(llm=llm, prompts=PROMPTS, settings_reader=make_reader())
    return Pipeline(fake_steps(analyze=lambda ctx: analyze.run(ctx)))


async def test_full_analyze_run_through_the_real_runner(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """All five sub-steps of ``ANALYSIS_ORDER`` run inside the runner's transaction: type,
    summary, citation types, artifacts, embeddings."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        sections = await seed_parsed(session, paper)
        await ensure_defaults(session)
        # One outgoing citation with an in-text context (the classify_citations input) ...
        cited = await make_paper(session, title="Cited paper")
        session.add(
            Citation(
                citing_id=paper.id,
                cited_id=cited.id,
                sources=["s2"],
                contexts=[make_context("We build on their method [3].")],
            )
        )
        # ... and one availability section plus a regex candidate (the extract_artifacts input).
        session.add(
            PaperSection(
                paper_id=paper.id,
                ordinal=len(sections),
                kind=SectionKind.DATA_AVAILABILITY,
                heading="Data availability",
                text="Data are in GEO under GSE123456.",
            )
        )
        session.add(
            Artifact(
                paper_id=paper.id,
                kind=ArtifactKind.DATASET,
                url=None,
                label="GSE123456",
                source=SourceName.REGEX_EXTRACTED,
            )
        )
        await session.flush()
        item = await make_item(session, paper, start_step=StepName.ANALYZE)
    llm = make_llm(
        {
            LlmTask.CLASSIFY_CITATIONS: citations_responder(),
            LlmTask.EXTRACT_ARTIFACTS: artifacts_responder(
                {"GSE123456": (LlmArtifactKind.DATASET, "GEO dataset")}
            ),
        }
    )

    result = await claim_and_run(db_sm, analyze_pipeline(llm))

    assert result is QueueItemState.DONE
    # Every chat task ran exactly once, in ANALYSIS_ORDER (embed returns vectors, no chat call).
    assert [call.task for call in llm.calls] == CHAT_TASKS_IN_ORDER
    async with db_sm() as session:
        fresh_item = await get_item(session, item.id)
        assert fresh_item.state is QueueItemState.DONE
        paper_row = await get_paper(session, paper.id)
        assert paper_row.status is PaperStatus.READY
        assert paper_row.last_completed_step is StepName.REFERENCES
        # The step wrote its outputs through the runner's transaction (never committed itself):
        # T21a's classification + summary + embedding ...
        assert await llm_classification(session, paper.id) is not None
        assert await latest_summary(session, paper.id) is not None
        assert paper_row.embedding is not None and paper_row.embedding_model is not None
        # ... and T21b's citation classifications + artifact verdict.
        citation_rows = (
            (
                await session.execute(
                    select(CitationClassification).where(
                        CitationClassification.citation_id.in_(
                            select(Citation.id).where(Citation.citing_id == paper.id)
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        assert citation_rows
        assert all(row.source is ClassificationSource.LLM for row in citation_rows)
        artifacts = (
            (await session.execute(select(Artifact).where(Artifact.paper_id == paper.id)))
            .scalars()
            .all()
        )
        assert len(artifacts) == 1
        assert artifacts[0].source is SourceName.LLM_EXTRACTED
        # The accession verdict lands as a usable resolver link, with the raw id in the label.
        assert artifacts[0].url == "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE123456"
        assert "GSE123456" in (artifacts[0].label or "")


async def test_llm_unavailable_defers_the_item_without_consuming_an_attempt(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        await seed_parsed(session, paper)
        await ensure_defaults(session)
        item = await make_item(session, paper, start_step=StepName.ANALYZE)
    llm = make_llm()
    llm.unavailable = 1  # the first LLM call raises LlmUnavailable

    result = await claim_and_run(db_sm, analyze_pipeline(llm))

    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.attempts == 0  # defer does not consume an attempt
        assert fresh.not_before is not None
        assert "unavailable" in (fresh.last_error or "").lower()
        paper_row = await get_paper(session, paper.id)
        assert paper_row.status is PaperStatus.QUEUED  # left the in-step status
        # The defer rolled the step's transaction back: nothing was written.
        assert (
            await session.execute(
                select(PaperClassification).where(PaperClassification.paper_id == paper.id)
            )
        ).scalar_one_or_none() is None
        assert (
            await session.execute(select(Summary).where(Summary.paper_id == paper.id))
        ).scalar_one_or_none() is None


# --- build_steps wiring -----------------------------------------------------------------------


async def test_build_steps_wires_parse_and_analyze_when_grobid_and_llm_are_injected(
    settings: Settings,
) -> None:
    registry = build_steps(
        settings=settings,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
        grobid=FakeGrobidClient(),
        llm=FakeLlmClient(),
    )
    assert isinstance(registry[StepName.PARSE], ParseStep)
    assert isinstance(registry[StepName.ANALYZE], AnalyzeStep)
    assert registry[StepName.ANALYZE].name is StepName.ANALYZE
    assert registry._grobid is None and registry._llm_client is None  # injected: not owned
    await registry.aclose()  # must not raise on the fakes (no aclose attribute)


async def test_build_steps_keeps_noop_parse_and_analyze_when_sources_injected_without_clients(
    settings: Settings,
) -> None:
    registry = build_steps(
        settings=settings,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
    )
    assert isinstance(registry[StepName.PARSE], NoopStep)
    assert isinstance(registry[StepName.ANALYZE], NoopStep)
    assert registry._grobid is None and registry._llm_client is None
    await registry.aclose()


async def test_build_steps_builds_grobid_and_llm_clients_from_the_sessionmaker_and_owns_them(
    db_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    registry = build_steps(settings=settings, sessionmaker=db_sm)
    assert isinstance(registry[StepName.PARSE], ParseStep)
    assert isinstance(registry[StepName.ANALYZE], AnalyzeStep)
    assert registry._grobid is not None  # built by build_steps: owned by the registry
    assert registry._llm_client is not None
    await registry.aclose()  # closes the GROBID and LLM clients (and is idempotent)
    await registry.aclose()
