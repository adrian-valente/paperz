"""Review: ``classify_citations`` currency/staleness edge cases (focus 2 and 6).

- A *new* active citation-type key (admin adds a type; per ``admin.taxonomy`` a new key starts at
  version 1, so the max active version does not change) must make stored rows not-current —
  the same way a new paper-type key does for ``classify_type`` (whose composite prompt_version
  has one entry per active key).
- Deactivating the ``background`` type must not delete the no-context edges' rows and leave
  them permanently unclassifiable.
- A mixed failure across concurrent batches should defer (LlmUnavailable wins) rather than fail.
"""

import uuid
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, LlmTask
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.contracts.llm import LlmError, LlmUnavailable
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import CitationClassification, CitationType, PaperType
from paperz.pipeline.steps.analyze.classify_citations import ClassifyCitationsSubstep
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.schemas.llm_outputs import CitationEdgeClassification, ClassifyCitationsOutput
from tests.test_steps_analyze import PROMPTS, make_reader
from tests.test_steps_analyze_citations import (
    citations_responder,
    make_citation,
    make_context,
    make_paper,
)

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


async def llm_rows_for(
    session: AsyncSession, citation_id: uuid.UUID
) -> list[CitationClassification]:
    return list(
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == citation_id,
                    CitationClassification.source == ClassificationSource.LLM,
                )
            )
        )
        .scalars()
        .all()
    )


@pytest.mark.db
async def test_new_citation_type_key_makes_rows_not_current(db_session: AsyncSession) -> None:
    """Adding a NEW active citation type (version 1, so max(version) is unchanged) changes the
    prompt content; stored llm rows must not be considered current afterwards. T21a's
    classify_type detects this (per-key taxonomy entries in the composite prompt_version); the
    citation sub-step must too."""
    paper = await make_paper(db_session)
    await make_citation(db_session, paper, contexts=[make_context("We use A's tool.")])
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    substep = ClassifyCitationsSubstep()
    ctx = ctx_of(db_session, paper.id, llm)
    assert await substep.is_current(ctx) is False
    await substep.run(ctx)
    assert await substep.is_current(ctx) is True  # sanity: current right after the run

    # Admin adds a brand-new citation type key at version 1 (max version stays 1).
    db_session.add(
        CitationType(
            key="new_type",
            name="New type",
            description="d",
            prompt_hint="h",
            active=True,
            version=1,
        )
    )
    await db_session.flush()
    assert await substep.is_current(ctx) is False, (
        "a new active citation_types key changed the prompt but the stored rows are still "
        "'current' (composite prompt_version only carries citation_types@v<max>)"
    )


@pytest.mark.db
async def test_new_paper_type_key_is_detected_by_classify_type(db_session: AsyncSession) -> None:
    """Contrast: classify_type's composite prompt_version has one entry per active paper_types
    key, so a new key IS detected (this is the behavior the citation sub-step should mirror)."""
    from paperz.models.analysis import PaperClassification

    paper = await make_paper(db_session)
    method = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=method.id,
            source=ClassificationSource.LLM,
            model="mistral/mistral-large-4",
            prompt_version="classify_type@v1|paper_types:method@v1",
            paper_type_version=1,
        )
    )
    await db_session.flush()
    # Craft the stored version as the sub-step would have computed it at write time:
    from paperz.pipeline.steps.analyze.common import (
        current_prompt_version,
        load_active_paper_types,
        paper_type_versions,
    )

    types = await load_active_paper_types(db_session)
    stored_version = await current_prompt_version(
        PROMPTS, LlmTask.CLASSIFY_TYPE, paper_type_versions(types)
    )
    row = (
        await db_session.execute(
            select(PaperClassification).where(PaperClassification.paper_id == paper.id)
        )
    ).scalar_one()
    row.prompt_version = stored_version
    await db_session.flush()

    substep = ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader())
    llm = FakeLlmClient()
    ctx = ctx_of(db_session, paper.id, llm)
    assert await substep.is_current(ctx) is True

    db_session.add(PaperType(key="brand_new", name="Brand new", active=True, version=1))
    await db_session.flush()
    assert await substep.is_current(ctx) is False


@pytest.mark.db
async def test_deactivated_background_type_must_not_wipe_no_context_rows(
    db_session: AsyncSession,
) -> None:
    """If the active taxonomy no longer has a ``background`` key, a run must not DELETE the
    no-context edges' existing llm rows and leave them unclassifiable forever."""
    paper = await make_paper(db_session)
    no_context = await make_citation(db_session, paper, contexts={})  # no contexts at all
    await make_citation(db_session, paper, contexts=[make_context("We build on A.")])
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    substep = ClassifyCitationsSubstep()
    ctx = ctx_of(db_session, paper.id, llm)
    await substep.run(ctx)
    assert len(await llm_rows_for(db_session, no_context.id)) == 1  # background fallback row

    # Admin deactivates the background type.
    await db_session.execute(
        update(CitationType).where(CitationType.key == "background").values(active=False)
    )
    await db_session.flush()

    await substep.run(ctx)  # re-run (not current anymore)
    rows = await llm_rows_for(db_session, no_context.id)
    assert rows, (
        "the no-context edge lost its llm classification rows: _write_rows deletes all llm rows "
        "for the paper's edges before knowing it has a verdict for each of them"
    )
    assert await substep.is_current(ctx) is True, "after a successful run the sub-step is current"


@pytest.mark.db
async def test_mixed_batch_failure_prefers_defer_over_permanent_failure(
    db_session: AsyncSession,
) -> None:
    """21 context edges -> 2 concurrent batches. If one batch hits LlmUnavailable (provider down)
    and another hits LlmError (invalid output), the step should defer, not fail the item: the
    runner treats LlmUnavailable as a no-attempt defer."""
    paper = await make_paper(db_session)
    for _ in range(21):
        await make_citation(db_session, paper, contexts=[make_context("ctx")])
    state = {"n": 0}

    def flaky(messages: Any, output_model: type[BaseModel]) -> BaseModel:
        state["n"] += 1
        if state["n"] == 1:
            raise LlmError("invalid output twice")
        raise LlmUnavailable(60.0)

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: flaky})
    substep = ClassifyCitationsSubstep()
    with pytest.raises(LlmUnavailable):
        await substep.run(ctx_of(db_session, paper.id, llm))


@pytest.mark.db
async def test_duplicate_echoed_edge_id_writes_one_row_set(db_session: AsyncSession) -> None:
    """Regression: a duplicated echoed edge_id in one answer must not duplicate rows."""
    paper = await make_paper(db_session)
    citation = await make_citation(db_session, paper, contexts=[make_context("ctx")])

    def dup(messages: Any, output_model: type[BaseModel]) -> BaseModel:
        content = messages[-1]["content"]
        edge_id = content.split("edge_id: ", 1)[1].splitlines()[0].strip()
        edge = CitationEdgeClassification(
            edge_id=edge_id, types=["uses_method"], confidence=0.9, rationale="r"
        )
        return ClassifyCitationsOutput(edges=[edge, edge])

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: dup})
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx_of(db_session, paper.id, llm))
    assert len(await llm_rows_for(db_session, citation.id)) == 1
