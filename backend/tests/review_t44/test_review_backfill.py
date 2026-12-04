"""Adversarial review tests for T44 — the backfill's stale-set vs papers the embed sub-step
cannot serve: a paper with a PDF but no parsed text is stale for the currency rule (expected basis
FULL_TEXT because it has a PDF), but the ``analyze`` step skips it entirely ("has a PDF but not
parsed yet: nothing to analyze"), so a reprocess would be a no-op. The review found the backfill
selected it (re-enqueued on every run); the integrator's fix leaves such papers out of
``stale_embedding_papers``, which this test now pins."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import PdfStatus, QueueItemKind, QueueItemState
from paperz.contracts.fakes import RecordingPublisher
from paperz.contracts.pipeline import StepResult
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
from paperz.search.backfill import stale_embedding_papers
from tests.test_t44_support import make_artifact, make_paper
from tests.test_u2_support import active_prompts, make_llm, make_reader, make_step_ctx

pytestmark = pytest.mark.db


async def test_backfill_skips_pdf_but_unparsed_paper_whose_reprocess_would_be_a_noop(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    # A library paper (status ready, so in the library scope) that has a PDF artifact but no
    # parsed text (paper_texts) and no embedding — e.g. its parse failed.
    paper = await make_paper(
        db_session,
        title="PDF found but parse failed",
        abstract="A paper about attention.",
        pdf_status=PdfStatus.FOUND,
    )
    await make_artifact(db_session, paper)
    db_session.add(
        QueueItem(
            id=uuid.uuid4(),
            paper_id=paper.id,
            kind=QueueItemKind.REPROCESS,
            state=QueueItemState.QUEUED,
            priority=80,
            depth=0,
            steps=None,
            analysis_substeps=[AnalysisSubstepName.EMBED],
        )
    )
    await db_session.flush()

    # Stale for the currency rule (expected basis is FULL_TEXT because it has a PDF), but the
    # backfill leaves it out.
    stale = {p.id for p in await stale_embedding_papers(db_session)}
    assert paper.id not in stale
    state = (
        await analysis_output_staleness(db_session, paper.id, substeps=(AnalysisSubstepName.EMBED,))
    )[0]
    assert not state.current

    # The reprocess the backfill enqueues (analyze restricted to [embed]) is a no-op: the
    # analyze step skips papers with a PDF but no parsed text, so no embedding is written.
    llm = make_llm()
    step = AnalyzeStep(
        llm=llm,
        prompts=await active_prompts(db_session),
        settings_reader=await make_reader(db_session),
    )
    publisher = RecordingPublisher()
    ctx = make_step_ctx(db_session, paper.id, publisher)
    # Point the step ctx at the real queue item so analysis_substeps=[embed] applies.
    item = (
        await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalar_one()
    ctx.queue_item_id = item.id
    result = await step.run(ctx)
    assert result == StepResult.proceed()
    await db_session.flush()
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.embedding is None  # nothing ran
    assert llm.embedded == []

    # ...which is why the backfill does not select it.
    assert paper.id not in {p.id for p in await stale_embedding_papers(db_session)}
