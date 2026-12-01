"""Review tests (T32): the wiring driven through the REAL runner (``Dispatcher`` + ``Pipeline``).

U2's review found a bug that only appears through the real runner (the runner commits the in-step
``papers.status`` before the step body runs). These tests drive queue items through the real
dispatcher to check the same for the ``label`` sub-step: ``analysis_substeps=[label]``, the
needs_pdf abstract backfill, the ``pdf_search`` hook, and the rollback of label writes when a
later sub-step fails permanently.
"""

import uuid
from collections.abc import Mapping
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
from paperz.contracts.fakes import FakePdfCandidateProvider, InMemoryBlobStore
from paperz.contracts.labels import LabelCreatedBy
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, LlmError
from paperz.contracts.pipeline import PIPELINE_ORDER, Step, StepName
from paperz.core.settings import Settings
from paperz.labels.dedup import label_embedding_text
from paperz.llm.defaults import ensure_defaults
from paperz.llm.pg_repos import PgPromptRepo
from paperz.llm.settings import DbSettingsReader
from paperz.models.labels import Label, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.papers import Paper
from paperz.pipeline.base import NoopStep, Pipeline
from paperz.pipeline.steps import _needs_pdf_classifier
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from paperz.queue.dispatcher import Dispatcher
from paperz.schemas.analysis import ClassificationBasis
from tests.test_queue_support import TEST_POLL, get_item, get_paper, make_item
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_steps_analyze import seed_parsed
from tests.test_t32_label_substep import ControlledEmbedLlm, label_responder, vec
from tests.test_u2_support import LONG_ABSTRACT, classify_responder

pytestmark = pytest.mark.db


async def seed_pool(session: AsyncSession, *, label_name: str = "GNNs") -> LabelPool:
    pool = LabelPool(name=f"Topics {uuid.uuid4().hex[:6]}", description="d")
    session.add(pool)
    await session.flush()
    session.add(
        Label(
            pool_id=pool.id,
            name=label_name,
            description="d",
            embedding=vec(1.0),
            embedding_model=DEFAULT_EMBED_MODEL,
            created_by=LabelCreatedBy.USER,
        )
    )
    await session.flush()
    return pool


def make_pipeline(
    db_sm: async_sessionmaker[AsyncSession], real_steps: Mapping[StepName, Step]
) -> Pipeline:
    steps: dict[StepName, Step] = {name: NoopStep(name) for name in PIPELINE_ORDER}
    steps.update(real_steps)
    return Pipeline(steps)


async def claim_and_run(
    db_sm: async_sessionmaker[AsyncSession], pipeline: Pipeline
) -> tuple[uuid.UUID, QueueItemState]:
    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return item_id, await dispatcher.process_claimed(item_id)


def make_analyze(db_sm: async_sessionmaker[AsyncSession], llm: ControlledEmbedLlm) -> AnalyzeStep:
    return AnalyzeStep(
        llm=llm, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )


async def test_runner_honours_analysis_substeps_label_only(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A reprocess of ``analyze`` with ``queue_items.analysis_substeps = [label]`` through the
    real runner runs ONLY the labelling sub-step (classify/summarize/embed are not even called —
    the fake would raise ``LlmError`` for them)."""
    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Runner label-only paper",
            doi=f"10.5555/rv-t32-lo-{uuid.uuid4().hex[:8]}",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.ANALYZING,
            pdf_status=PdfStatus.FOUND,
            last_completed_step=StepName.PARSE,
        )
        session.add(paper)
        await session.flush()
        await seed_parsed(session, paper)
        await seed_pool(session)
        item = await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            start_step=StepName.ANALYZE,
            steps=[StepName.ANALYZE],
        )
        item.analysis_substeps = [AnalysisSubstepName.LABEL]
        await session.flush()
        paper_id, item_id = paper.id, item.id

    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    _, result = await claim_and_run(
        db_sm, make_pipeline(db_sm, {StepName.ANALYZE: make_analyze(db_sm, llm)})
    )

    assert result is QueueItemState.DONE
    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    async with db_sm() as session:
        rows = (
            (await session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
            .scalars()
            .all()
        )
        item_after = await get_item(session, item_id)
    assert item_after.state is QueueItemState.DONE
    assert len(rows) == 1 and rows[0].source.value == "llm"


async def test_runner_needs_pdf_backfill_labels_from_abstract(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A parked ``needs_pdf`` paper reprocessed with ``analyze`` through the REAL runner (where
    ``_begin_step`` has already committed ``status = analyzing``) must still be recognized by its
    text/PDF state and get an abstract-basis labelling."""
    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Parked paper for the backfill",
            doi=f"10.5555/rv-t32-park-{uuid.uuid4().hex[:8]}",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.NEEDS_PDF,
            pdf_status=PdfStatus.NOT_FOUND,
            last_completed_step=StepName.PDF_SEARCH,
        )
        session.add(paper)
        await session.flush()
        await seed_pool(session)
        await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            start_step=StepName.ANALYZE,
            steps=[StepName.ANALYZE],
        )
        paper_id = paper.id

    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    _, result = await claim_and_run(
        db_sm, make_pipeline(db_sm, {StepName.ANALYZE: make_analyze(db_sm, llm)})
    )

    assert result is QueueItemState.DONE
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    label_call = llm.calls[-1]
    assert label_call.prompt_version is not None
    assert label_call.prompt_version.endswith("|basis=abstract")
    async with db_sm() as session:
        labelling = (
            await session.execute(
                select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper_id)
            )
        ).scalar_one()
        rows = (
            (await session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
            .scalars()
            .all()
        )
        paper_after = await get_paper(session, paper_id)
    assert basis_of_prompt_version(labelling.prompt_version) is ClassificationBasis.ABSTRACT
    assert len(rows) == 1
    assert paper_after.status is PaperStatus.NEEDS_PDF


async def test_runner_pdf_search_hook_labels_before_parking(
    db_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    """Through the real runner, ``pdf_search`` on a paper with no findable PDF runs the
    ``on_needs_pdf`` hook (classify then label from the abstract) before parking it."""
    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Paywalled paper for the hook",
            doi=f"10.5555/rv-t32-hook-{uuid.uuid4().hex[:8]}",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.PDF_SEARCH,
            pdf_status=PdfStatus.UNKNOWN,
            last_completed_step=StepName.RESOLVE,
        )
        session.add(paper)
        await session.flush()
        await seed_pool(session)
        await make_item(
            session,
            paper,
            kind=QueueItemKind.PROCESS,
            start_step=StepName.PDF_SEARCH,
            steps=[StepName.PDF_SEARCH],
        )
        paper_id = paper.id

    llm = ControlledEmbedLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    hook = _needs_pdf_classifier(llm, PgPromptRepo(db_sm), DbSettingsReader(db_sm))
    pdf_search = PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
        settings=settings,
        on_needs_pdf=hook,
    )
    _, result = await claim_and_run(db_sm, make_pipeline(db_sm, {StepName.PDF_SEARCH: pdf_search}))

    assert result in (QueueItemState.PARKED, QueueItemState.DONE)
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert llm.calls[-1].prompt_version is not None
    assert llm.calls[-1].prompt_version.endswith("|basis=abstract")
    async with db_sm() as session:
        paper_after = await get_paper(session, paper_id)
        labelling = (
            await session.execute(
                select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper_id)
            )
        ).scalar_one()
        rows = (
            (await session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
            .scalars()
            .all()
        )
    assert paper_after.status is PaperStatus.NEEDS_PDF
    assert basis_of_prompt_version(labelling.prompt_version) is ClassificationBasis.ABSTRACT
    assert len(rows) == 1


class PaperEmbedFails(ControlledEmbedLlm):
    """An LLM fake whose ``embed`` raises a permanent ``LlmError`` for the *paper* embedding text
    (title + abstract + tldr) but works for label texts — so the label sub-step succeeds and the
    later embed sub-step fails permanently."""

    def __init__(
        self, paper_title: str, responders: dict[LlmTask, Any], vectors: dict[str, Any]
    ) -> None:
        super().__init__(responders, vectors=vectors)
        self._paper_title = paper_title

    async def embed(self, texts: Any, *, paper_id: Any = None) -> Any:
        if any(self._paper_title in text for text in texts):
            raise LlmError("permanent embed failure")
        return await super().embed(texts, paper_id=paper_id)


async def test_runner_rolls_back_label_writes_when_a_later_substep_fails(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Transaction atomicity through the real runner: the label sub-step creates a label and
    publishes ``LabelCreated``, then the embed sub-step fails permanently — the whole step
    transaction (label row, ``paper_labels``, ``paper_pool_labelings`` and the pg_notify event,
    which is only delivered on commit) must roll back."""
    title = "Rollback probe paper"
    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title=title,
            doi=f"10.5555/rv-t32-rb-{uuid.uuid4().hex[:8]}",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.ANALYZING,
            pdf_status=PdfStatus.FOUND,
            last_completed_step=StepName.PARSE,
        )
        session.add(paper)
        await session.flush()
        await seed_parsed(session, paper)
        await seed_pool(session)
        item = await make_item(
            session,
            paper,
            kind=QueueItemKind.REPROCESS,
            start_step=StepName.ANALYZE,
            steps=[StepName.ANALYZE],
        )
        item.analysis_substeps = [AnalysisSubstepName.LABEL, AnalysisSubstepName.EMBED]
        await session.flush()
        paper_id, item_id = paper.id, item.id

    proposal = ("Quantum Stuff", "q", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.0)}
    llm = PaperEmbedFails(
        title,
        {LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")], new=[proposal])},
        vectors,
    )
    _, result = await claim_and_run(
        db_sm, make_pipeline(db_sm, {StepName.ANALYZE: make_analyze(db_sm, llm)})
    )

    assert result is QueueItemState.QUEUED  # permanent failure counted an attempt, requeued
    async with db_sm() as session:
        item_after = await get_item(session, item_id)
        assert item_after.attempts == 1
        labels = (
            (await session.execute(select(Label).where(Label.name == "Quantum Stuff")))
            .scalars()
            .all()
        )
        rows = (
            (await session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
            .scalars()
            .all()
        )
        labellings = (
            (
                await session.execute(
                    select(PaperPoolLabeling).where(PaperPoolLabeling.paper_id == paper_id)
                )
            )
            .scalars()
            .all()
        )
    assert labels == [], "the created label survived the step rollback"
    assert rows == [], "paper_labels survived the step rollback"
    assert labellings == [], "paper_pool_labelings survived the step rollback"
