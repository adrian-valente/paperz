"""Tests for the ``pdf_search`` hook — abstract-basis classification right before parking.

When no open-access PDF is found, ``pdf_search`` parks the paper as ``needs_pdf`` as before, but
first calls the injected ``on_needs_pdf`` hook (wired in ``pipeline.steps.build_steps`` to the
analyze package's ``classify_type`` sub-step, abstract path). The hook classifies the type from
the title + abstract with the same prompt template and taxonomy, and records the basis as a
``|basis=abstract`` part of the row's composite ``prompt_version``.

Covered here: parking still happens with the classification written (fake LLM); no abstract (or a
trivially short one) → no LLM call, still parks; ``LlmUnavailable`` / permanent ``LlmError`` →
still parks, no classification (retryable via a reprocess of ``analyze``); and the production
wiring through :func:`paperz.pipeline.steps.build_steps`.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask, PaperStatus, PdfStatus
from paperz.contracts.fakes import (
    FakeLlmClient,
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingPublisher,
)
from paperz.contracts.llm import DEFAULT_LLM_MODEL, LlmError
from paperz.contracts.pipeline import StepContext, StepName
from paperz.core.settings import Settings
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperType
from paperz.models.papers import Paper
from paperz.pipeline.steps import AnalyzeStep, build_steps
from paperz.pipeline.steps.analyze.common import llm_classification
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from tests.test_abstract_basis_support import (
    LONG_ABSTRACT,
    active_prompts,
    build_substep,
    classify_responder,
    make_analysis_ctx,
    make_llm,
    make_reader,
    make_step_ctx,
)

pytestmark = pytest.mark.db

DOI = "10.5555/u2-pdf-search"


def make_step(
    settings: Settings,
    db: AsyncSession,
    llm: FakeLlmClient,
    *,
    with_hook: bool = True,
) -> PdfSearchStep:
    """A ``PdfSearchStep`` with no OA candidates, plus the U2 hook in the production shape: the
    ``classify_type`` sub-step's abstract path on the step's session (what
    :func:`paperz.pipeline.steps._needs_pdf_classifier` builds in ``build_steps``)."""

    async def hook(ctx: StepContext) -> None:
        substep = await build_substep(db)
        await substep.run_from_abstract(make_analysis_ctx(db, ctx.paper_id, llm))

    return PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider({}),  # no OA copy anywhere
        blob_store=InMemoryBlobStore(),
        settings=settings,
        on_needs_pdf=hook if with_hook else None,
    )


async def make_parking_paper(db: AsyncSession, abstract: str | None) -> Paper:
    paper = Paper(
        title="Recurrent neural networks as versatile tools of neuroscience research",
        doi=DOI,
        abstract=abstract,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.UNKNOWN,
    )
    db.add(paper)
    await db.flush()
    return paper


async def test_pdf_search_parks_and_writes_abstract_classification(
    db_session: AsyncSession, settings: Settings
) -> None:
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})

    step = make_step(settings, db_session, llm)
    result = await step.run(make_step_ctx(db_session, paper.id))

    # Parks exactly as before.
    assert result.outcome == "park" and result.reason == "needs_pdf"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF and row.pdf_status == PdfStatus.NOT_FOUND
    # One classify_type call, on title + abstract only, with the basis in the prompt version.
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE]
    call = llm.calls[0]
    assert call.paper_id == paper.id
    assert call.prompt_version is not None and call.prompt_version.endswith("|basis=abstract")
    user_message = call.messages[-1]["content"]
    assert "Recurrent neural networks as versatile tools" in user_message
    assert "versatile tools for neuroscience research" in user_message  # the abstract is sent
    assert "Prior work did Y" not in user_message  # no section text (there is none)
    # The classification row records the basis.
    classification = await llm_classification(db_session, paper.id)
    assert classification is not None
    assert classification.source.value == "llm"
    assert classification.prompt_version == call.prompt_version
    assert classification.model == DEFAULT_LLM_MODEL
    assert classification.stale is False
    opinion = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "opinion", PaperType.active.is_(True))
        )
    ).scalar_one()
    assert classification.primary_type_id == opinion.id
    assert classification.paper_type_version == opinion.version


async def test_pdf_search_without_abstract_parks_without_llm_call(
    db_session: AsyncSession, settings: Settings
) -> None:
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, abstract=None)
    llm = make_llm()

    result = await make_step(settings, db_session, llm).run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert llm.calls == []
    assert await llm_classification(db_session, paper.id) is None
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF


async def test_pdf_search_with_trivially_short_abstract_skips_the_call(
    db_session: AsyncSession, settings: Settings
) -> None:
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, abstract="We study a thing.")
    llm = make_llm()

    result = await make_step(settings, db_session, llm).run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert llm.calls == []
    assert await llm_classification(db_session, paper.id) is None


async def test_pdf_search_llm_unavailable_still_parks(
    db_session: AsyncSession, settings: Settings
) -> None:
    """``LlmUnavailable`` must not block parking: log and park anyway (the classification is
    retried by reprocessing ``analyze``)."""
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)
    llm = make_llm()
    llm.unavailable = 1  # the next call raises LlmUnavailable

    result = await make_step(settings, db_session, llm).run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert len(llm.calls) == 1  # the call was attempted (and recorded) before failing
    assert await llm_classification(db_session, paper.id) is None
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF


async def test_pdf_search_permanent_llm_error_still_parks(
    db_session: AsyncSession, settings: Settings
) -> None:
    """A permanent ``LlmError`` must not fail the item either: log, park, no classification."""
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)

    def bad(messages: object, output_model: object) -> None:
        raise LlmError("llm output for task classify_type failed validation twice")

    llm = make_llm({LlmTask.CLASSIFY_TYPE: bad})

    result = await make_step(settings, db_session, llm).run(make_step_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert await llm_classification(db_session, paper.id) is None
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF


async def test_pdf_search_without_hook_keeps_old_behavior(
    db_session: AsyncSession, settings: Settings
) -> None:
    """No hook injected (no LLM client in the build): parking is unchanged, no LLM call."""
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)
    llm = make_llm()

    result = await make_step(settings, db_session, llm, with_hook=False).run(
        make_step_ctx(db_session, paper.id)
    )

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert llm.calls == []
    assert await llm_classification(db_session, paper.id) is None


async def test_production_hook_publishes_classify_type_progress(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Finding-4 fix: the wired hook (:func:`paperz.pipeline.steps._needs_pdf_classifier`)
    publishes a ``classify_type`` (and, since T44, an ``embed``) ``AnalysisProgress`` event —
    like the analyze step's sub-step loop — so the queue view shows the LLM work happening
    inside ``pdf_search`` while parking."""
    from paperz.contracts.events import AnalysisProgress
    from paperz.pipeline.steps import _needs_pdf_classifier

    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    publisher = RecordingPublisher()
    hook = _needs_pdf_classifier(
        llm, await active_prompts(db_session), await make_reader(db_session)
    )

    ctx = make_step_ctx(db_session, paper.id, publisher)
    await hook(ctx)

    events = [e for e in publisher.events if isinstance(e, AnalysisProgress)]
    # T44: the hook also embeds the paper from the title + abstract before parking; since 0022
    # it also labels against the vocabulary from the title + abstract.
    assert [e.substep for e in events] == ["classify_type", "label", "embed"]
    assert events[0].paper_id == paper.id and events[0].item_id == ctx.queue_item_id
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert len(llm.embedded) == 2  # the label candidate ranking + the abstract-basis embedding
    classification = await llm_classification(db_session, paper.id)
    assert classification is not None
    assert classification.prompt_version is not None
    assert classification.prompt_version.endswith("|basis=abstract")


async def test_build_steps_wires_the_hook_into_pdf_search(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Production wiring: ``build_steps`` with an LLM client gives ``pdf_search`` the
    abstract-classification hook (and a real ``analyze`` step), so parking writes the
    abstract-basis classification."""
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})

    registry = build_steps(
        settings=settings,
        clients={},
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
        llm=llm,
        prompts=await active_prompts(db_session),
        settings_reader=await make_reader(db_session),
    )
    try:
        assert isinstance(registry[StepName.ANALYZE], AnalyzeStep)
        result = await registry[StepName.PDF_SEARCH].run(make_step_ctx(db_session, paper.id))

        assert result.outcome == "park" and result.reason == "needs_pdf"
        assert [call.task for call in llm.calls] == [
            LlmTask.CLASSIFY_TYPE,
            LlmTask.LABEL_PAPER,
        ]
        classification = await llm_classification(db_session, paper.id)
        assert classification is not None
        assert classification.prompt_version is not None
        assert classification.prompt_version.endswith("|basis=abstract")
    finally:
        await registry.aclose()


async def test_build_steps_without_llm_has_no_hook(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Without an LLM client (tests that inject source clients only) there is no hook and
    parking behaves exactly as in sprint 1."""
    await ensure_defaults(db_session)
    paper = await make_parking_paper(db_session, LONG_ABSTRACT)

    registry = build_steps(
        settings=settings,
        clients={},
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
    )
    try:
        result = await registry[StepName.PDF_SEARCH].run(make_step_ctx(db_session, paper.id))
        assert result.outcome == "park" and result.reason == "needs_pdf"
        assert await llm_classification(db_session, paper.id) is None
        row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
        assert row.status == PaperStatus.NEEDS_PDF
    finally:
        await registry.aclose()
