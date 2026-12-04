"""T32 wiring tests: the ``analyze`` orchestrator and the ``pdf_search`` hook with the ``label``
sub-step registered — planning sprint 3 T32 (design §6.5c, U2 branch).

Covered: ``queue_items.analysis_substeps`` restricting a run to ``[label]`` (full-text and
needs_pdf papers); the no-text/no-PDF branch running **classify_type and label** from the
abstract; the ``pdf_search`` ``on_needs_pdf`` hook classifying then labelling from the abstract
with LLM errors never blocking parking (U2 semantics); the full ``analyze`` run labelling with
the summary written in the same run (and skipping everything on a second run); ``LlmUnavailable``
deferring the item through the real runner when a pool exists. No live network, no real LLM.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import (
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
)
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.fakes import (
    FakeLlmClient,
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.core.settings import Settings
from paperz.llm.defaults import ensure_defaults
from paperz.models.labels import LabelPool, PaperPoolLabeling
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.base import Pipeline
from paperz.pipeline.steps import _needs_pdf_classifier, build_steps
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from paperz.queue.dispatcher import Dispatcher
from paperz.schemas.analysis import ClassificationBasis
from tests.test_queue_support import TEST_POLL, get_item, make_item  # fixture re-export
from tests.test_queue_support import db_sm as db_sm
from tests.test_steps_analyze import make_paper as make_queue_paper
from tests.test_steps_analyze import seed_parsed
from tests.test_t32_label_substep import (
    PROMPTS,
    READER,
    ControlledEmbedLlm,
    label_responder,
    make_fulltext_paper,
    make_label,
    make_pool,
    seed_classification_and_summary,
    vec,
)
from tests.test_u2_support import (
    LONG_ABSTRACT,
    classify_responder,
    make_needs_pdf_paper,
    make_step_ctx,
    summarize_responder,
)

pytestmark = pytest.mark.db


def make_step_ctx_with_item(
    db: AsyncSession, paper_id: uuid.UUID, item_id: uuid.UUID, publisher: RecordingPublisher
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=item_id,
        kind=QueueItemKind.REPROCESS,
        depth=0,
        exploration_run_id=None,
        session=db,
        enqueue=RecordingEnqueuer(),
        publish=publisher,
    )


def make_analyze_step(llm: FakeLlmClient) -> AnalyzeStep:
    return AnalyzeStep(llm=llm, prompts=PROMPTS, settings_reader=READER)


async def add_queue_item(
    db: AsyncSession,
    paper: Paper,
    analysis_substeps: list[AnalysisSubstepName] | None,
) -> QueueItem:
    item = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.REPROCESS,
        state=QueueItemState.QUEUED,
        analysis_substeps=analysis_substeps,
    )
    db.add(item)
    await db.flush()
    return item


async def make_labelled_pool(db: AsyncSession) -> tuple[LabelPool, Any]:
    pool = await make_pool(db)
    label = await make_label(db, pool, "GNNs", "graph neural networks", embedding=vec(1.0))
    return pool, label


# --- analysis_substeps ---------------------------------------------------------------------------


async def test_analysis_substeps_label_only_runs_just_labelling_on_full_text_paper(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_labelled_pool(db_session)
    item = await add_queue_item(db_session, paper, [AnalysisSubstepName.LABEL])
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
            LlmTask.CLASSIFY_TYPE: classify_responder("method"),
            LlmTask.SUMMARIZE: summarize_responder,
        }
    )
    publisher = RecordingPublisher()
    step = make_analyze_step(llm)

    result = await step.run(make_step_ctx_with_item(db_session, paper.id, item.id, publisher))

    assert result == StepResult.proceed()
    # Only the label sub-step ran — classify_type/summarize were restricted out by the queue item.
    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [AnalysisSubstepName.LABEL.value]


async def test_analysis_substeps_label_only_on_needs_pdf_paper_labels_from_abstract(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    await make_labelled_pool(db_session)
    item = await add_queue_item(db_session, paper, [AnalysisSubstepName.LABEL])
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
        }
    )
    publisher = RecordingPublisher()
    step = make_analyze_step(llm)

    result = await step.run(make_step_ctx_with_item(db_session, paper.id, item.id, publisher))

    assert result == StepResult.proceed()
    # Only labelling ran (no classify_type call), from the abstract basis.
    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    call = llm.calls[0]
    assert call.prompt_version is not None and call.prompt_version.endswith("|basis=abstract")
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [AnalysisSubstepName.LABEL.value]
    labelling = (
        await db_session.execute(
            select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper.id)
        )
    ).scalar_one()
    assert basis_of_prompt_version(labelling.prompt_version) is ClassificationBasis.ABSTRACT


# --- the no-text/no-PDF branch -------------------------------------------------------------------


async def test_needs_pdf_branch_runs_abstract_basis_substeps(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    pool, _label = await make_labelled_pool(db_session)
    item = await add_queue_item(db_session, paper, None)  # no restriction
    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    publisher = RecordingPublisher()
    step = make_analyze_step(llm)

    result = await step.run(make_step_ctx_with_item(db_session, paper.id, item.id, publisher))

    assert result == StepResult.proceed()
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert llm.calls[1].prompt_version is not None
    assert llm.calls[1].prompt_version.endswith("|basis=abstract")
    # T44: the embed sub-step also ran on the abstract basis (title + abstract only).
    assert len(llm.embedded) == 1
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]
    labelling = (
        await db_session.execute(
            select(PaperPoolLabeling).where(
                PaperPoolLabeling.paper_id == paper.id, PaperPoolLabeling.pool_id == pool.id
            )
        )
    ).scalar_one()
    assert labelling.prompt_version == llm.calls[1].prompt_version
    # A second run with everything current does nothing.
    llm2 = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    publisher2 = RecordingPublisher()
    result = await step.run(make_step_ctx_with_item(db_session, paper.id, item.id, publisher2))
    assert result == StepResult.proceed()
    assert llm2.calls == [] and publisher2.events == []


# --- the pdf_search hook -------------------------------------------------------------------------


async def test_pdf_search_hook_runs_abstract_basis_substeps(
    db_session: AsyncSession, settings: Settings
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session, status=PaperStatus.PDF_SEARCH)
    await make_labelled_pool(db_session)
    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    publisher = RecordingPublisher()
    hook = _needs_pdf_classifier(llm, PROMPTS, READER)

    await hook(make_step_ctx(db_session, paper.id, publisher))

    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert llm.calls[1].prompt_version is not None
    assert llm.calls[1].prompt_version.endswith("|basis=abstract")
    assert len(llm.embedded) == 1  # T44: the hook also embeds from the title + abstract
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]


async def test_pdf_search_hook_without_pools_classifies_and_embeds(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session, status=PaperStatus.PDF_SEARCH)
    llm = ControlledEmbedLlm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    publisher = RecordingPublisher()
    hook = _needs_pdf_classifier(llm, PROMPTS, READER)

    await hook(make_step_ctx(db_session, paper.id, publisher))

    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE]
    assert len(llm.embedded) == 1  # T44: the abstract-basis embedding runs even without pools
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [AnalysisSubstepName.CLASSIFY_TYPE.value, AnalysisSubstepName.EMBED.value]


async def test_pdf_search_still_parks_when_the_hook_hits_llm_errors(
    db_session: AsyncSession, settings: Settings
) -> None:
    """LLM errors never block parking (U2 semantics): with a pool present and the provider down,
    the hook raises, ``pdf_search`` logs it, and the paper still parks as ``needs_pdf``."""
    await ensure_defaults(db_session)
    paper = Paper(
        title="A paywalled paper",
        doi=f"10.5555/t32-park-{uuid.uuid4().hex[:8]}",
        abstract=LONG_ABSTRACT,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.UNKNOWN,
    )
    db_session.add(paper)
    await make_labelled_pool(db_session)
    await db_session.flush()
    llm = ControlledEmbedLlm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    llm.unavailable = 1  # the first LLM call (classify_type) raises LlmUnavailable
    hook = _needs_pdf_classifier(llm, PROMPTS, READER)
    step = PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
        settings=settings,
        on_needs_pdf=hook,
    )

    result = await step.run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status is PaperStatus.NEEDS_PDF
    # The labelling never ran (the hook aborted on the first sub-step), but nothing was written
    # half-way: no labelling row, and the classification was rolled into the same parked step.
    assert (
        await db_session.execute(
            select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper.id)
        )
    ).scalar_one_or_none() is None


async def test_build_steps_wires_classify_and_label_into_the_pdf_search_hook(
    db_session: AsyncSession, settings: Settings
) -> None:
    await ensure_defaults(db_session)
    paper = Paper(
        title="Another paywalled paper",
        doi=f"10.5555/t32-wire-{uuid.uuid4().hex[:8]}",
        abstract=LONG_ABSTRACT,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.UNKNOWN,
    )
    db_session.add(paper)
    await make_labelled_pool(db_session)
    await db_session.flush()
    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    registry = build_steps(
        settings=settings,
        clients={},
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
        llm=llm,
        prompts=PROMPTS,
        settings_reader=READER,
    )
    pdf_search = registry[StepName.PDF_SEARCH]
    assert isinstance(pdf_search, PdfSearchStep)

    result = await pdf_search.run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park"
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    await registry.aclose()


# --- full analyze run ---------------------------------------------------------------------------


async def test_full_analyze_run_labels_with_the_summary_of_the_same_run(
    db_session: AsyncSession,
) -> None:
    """Labelling runs after the summary in ANALYSIS_ORDER, so the ``label_paper`` prompt carries
    the tldr/contributions written by the ``summarize`` sub-step in the same run; a second run
    skips everything."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await make_labelled_pool(db_session)
    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("method"),
            LlmTask.SUMMARIZE: summarize_responder,
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "GNNs everywhere")]),
        }
    )
    publisher = RecordingPublisher()
    step = make_analyze_step(llm)
    ctx = make_step_ctx(db_session, paper.id, publisher)

    result = await step.run(ctx)

    assert result == StepResult.proceed()
    assert [call.task for call in llm.calls] == [
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE,
        LlmTask.LABEL_PAPER,
    ]
    label_call = llm.calls[2]
    user_msg = label_call.messages[-1]["content"]
    assert "We propose X and evaluate it." in user_msg  # the tldr of this run's summary
    assert "X" in user_msg  # contributions
    # The llm paper_labels row was written.
    from paperz.models.labels import PaperLabel

    rows = (
        (await db_session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].rationale == "GNNs everywhere"
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert AnalysisSubstepName.LABEL.value in events

    # Second run: everything current, nothing re-runs.
    llm2 = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("method"),
            LlmTask.SUMMARIZE: summarize_responder,
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    publisher2 = RecordingPublisher()
    result = await step.run(make_step_ctx(db_session, paper.id, publisher2))
    assert result == StepResult.proceed()
    assert llm2.calls == [] and publisher2.events == []


async def test_runner_defers_on_llm_unavailable_when_a_pool_exists(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Through the real runner: with a pool present, an ``LlmUnavailable`` in the labelling call
    defers the item (back to ``queued``, no attempt consumed, step rolled back)."""
    async with db_sm() as session, session.begin():
        paper = await make_queue_paper(session)
        await seed_parsed(session, paper)
        await ensure_defaults(session)
        pool = LabelPool(name="Topics", description="d")
        session.add(pool)
        await session.flush()
        from paperz.contracts.labels import LabelCreatedBy
        from paperz.models.labels import Label

        session.add(
            Label(pool_id=pool.id, name="GNNs", description="d", created_by=LabelCreatedBy.USER)
        )
        item = await make_item(session, paper, start_step=StepName.ANALYZE)
    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("method"),
            LlmTask.SUMMARIZE: summarize_responder,
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    llm.unavailable = 3  # classify, summarize, label all raise LlmUnavailable
    analyze = make_analyze_step(llm)
    pipeline = Pipeline(fake_steps_for(analyze))

    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    result = await dispatcher.process_claimed(item_id)

    assert result is QueueItemState.QUEUED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.QUEUED
        assert fresh.attempts == 0
        assert fresh.not_before is not None
        from paperz.models.labels import PaperPoolLabeling

        assert (
            await session.execute(
                select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper.id)
            )
        ).scalar_one_or_none() is None


def fake_steps_for(analyze: AnalyzeStep) -> Any:
    from paperz.queue.fakes import fake_steps

    return fake_steps(analyze=lambda ctx: analyze.run(ctx))
