""": the ``embed`` sub-step runs on ``needs_pdf`` papers from title + abstract
(abstract basis, ``|basis=abstract`` on ``papers.embedding_model``), and the embedding is redone
from the full text after a parse (currency rule) — wired into the ``analyze`` step's needs_pdf
branch and the ``pdf_search`` abstract hook, and selected by the backfill
(the sprint plan).
"""

from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask, PdfStatus
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.fakes import RecordingPublisher
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.contracts.pipeline import StepResult
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Paper
from paperz.pipeline.steps import _needs_pdf_classifier
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.currency import (
    OutputStaleness,
    analysis_output_staleness,
    embedding_model_with_basis,
    split_embedding_model,
)
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.schemas.analysis import ClassificationBasis
from paperz.search.backfill import stale_embedding_papers
from tests.test_abstract_basis_support import (
    active_prompts,
    classify_responder,
    make_analysis_ctx,
    make_llm,
    make_needs_pdf_paper,
    make_reader,
    make_step_ctx,
    seed_parsed,
)
from tests.test_search_support import make_artifact, make_paper, make_paper_type, make_summary, unit

pytestmark = pytest.mark.db


async def _paper_row(db: AsyncSession, paper_id: UUID) -> Paper:
    return (await db.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


async def _embed_states(db: AsyncSession, paper_id: UUID) -> list[OutputStaleness]:
    return await analysis_output_staleness(db, paper_id, substeps=(AnalysisSubstepName.EMBED,))


async def test_embedding_model_basis_round_trip() -> None:
    plain = embedding_model_with_basis(DEFAULT_EMBED_MODEL, ClassificationBasis.FULL_TEXT)
    assert plain == DEFAULT_EMBED_MODEL
    abstract = embedding_model_with_basis(DEFAULT_EMBED_MODEL, ClassificationBasis.ABSTRACT)
    assert abstract == f"{DEFAULT_EMBED_MODEL}|basis=abstract"
    assert split_embedding_model(abstract) == (DEFAULT_EMBED_MODEL, ClassificationBasis.ABSTRACT)
    assert split_embedding_model(plain) == (DEFAULT_EMBED_MODEL, ClassificationBasis.FULL_TEXT)
    assert split_embedding_model(None) == (None, ClassificationBasis.FULL_TEXT)


async def test_embed_substep_runs_from_abstract_on_needs_pdf(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    substep = EmbedSubstep(settings_reader=await make_reader(db_session))
    ctx = make_analysis_ctx(db_session, paper.id, llm)
    assert not await substep.is_current(ctx)

    await substep.run_from_abstract(ctx)
    await db_session.flush()

    row = await _paper_row(db_session, paper.id)
    assert row.embedding is not None
    model, basis = split_embedding_model(row.embedding_model)
    assert model == DEFAULT_EMBED_MODEL and basis is ClassificationBasis.ABSTRACT
    assert row.embedding_summary_version is None
    # Title + abstract only — no tldr, no chunks.
    assert llm.embedded == [f"{paper.title}\n\n{paper.abstract}"]
    # The currency rule treats the abstract-basis embedding as current while the paper is parked.
    assert (await _embed_states(db_session, paper.id))[0].current
    assert await substep.is_current(make_analysis_ctx(db_session, paper.id, llm))


async def test_abstract_embedding_is_redone_from_full_text_after_parse(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    substep = EmbedSubstep(settings_reader=await make_reader(db_session))
    await substep.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))
    await db_session.flush()

    # The paper gets its PDF and is parsed; the summarize sub-step writes a summary.
    await seed_parsed(db_session, paper)
    paper.pdf_status = PdfStatus.FOUND
    await make_artifact(db_session, paper)
    type_row = await make_paper_type(db_session, "method")
    await make_summary(db_session, paper, type_row, version=1, tldr="A short tldr.")
    await db_session.flush()

    states = await _embed_states(db_session, paper.id)
    assert not states[0].current
    assert "embedded from abstract" in (states[0].reason or "")

    llm2 = make_llm()
    substep2 = EmbedSubstep(settings_reader=await make_reader(db_session))
    ctx2 = make_analysis_ctx(db_session, paper.id, llm2)
    assert not await substep2.is_current(ctx2)
    await substep2.run(ctx2)
    await db_session.flush()

    row = await _paper_row(db_session, paper.id)
    model, basis = split_embedding_model(row.embedding_model)
    assert model == DEFAULT_EMBED_MODEL and basis is ClassificationBasis.FULL_TEXT
    assert row.embedding_summary_version == 1
    # The full-text path embeds title + abstract + tldr.
    assert "A short tldr." in llm2.embedded[0]
    assert (await _embed_states(db_session, paper.id))[0].current
    assert await substep2.is_current(make_analysis_ctx(db_session, paper.id, llm2))


async def test_analyze_needs_pdf_branch_runs_the_embed_substep(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    step = AnalyzeStep(
        llm=llm,
        prompts=await active_prompts(db_session),
        settings_reader=await make_reader(db_session),
    )
    publisher = RecordingPublisher()
    result = await step.run(make_step_ctx(db_session, paper.id, publisher))
    assert result == StepResult.proceed()
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert len(llm.embedded) == 2  # the label candidate ranking + the abstract-basis embedding
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]
    row = await _paper_row(db_session, paper.id)
    assert split_embedding_model(row.embedding_model)[1] is ClassificationBasis.ABSTRACT


async def test_pdf_search_hook_embeds_from_abstract_before_parking(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    publisher = RecordingPublisher()
    hook = _needs_pdf_classifier(
        llm, await active_prompts(db_session), await make_reader(db_session)
    )
    await hook(make_step_ctx(db_session, paper.id, publisher))
    assert len(llm.embedded) == 2  # label candidate ranking + abstract-basis paper embedding
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert AnalysisSubstepName.EMBED.value in events
    row = await _paper_row(db_session, paper.id)
    assert split_embedding_model(row.embedding_model)[1] is ClassificationBasis.ABSTRACT


async def test_backfill_selects_missing_then_current_then_stale_again(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    needs_pdf = await make_needs_pdf_paper(db_session)
    current = await make_paper(
        db_session, title="Current paper", abstract="A paper about attention.", embedding=unit(0)
    )
    ids = {p.id for p in await stale_embedding_papers(db_session)}
    assert needs_pdf.id in ids and current.id not in ids

    # After the abstract-basis embed the parked paper is current — not selected.
    substep = EmbedSubstep(settings_reader=await make_reader(db_session))
    await substep.run_from_abstract(make_analysis_ctx(db_session, needs_pdf.id, make_llm()))
    await db_session.flush()
    ids = {p.id for p in await stale_embedding_papers(db_session)}
    assert needs_pdf.id not in ids

    # Once parsed, the abstract-basis embedding is stale again — selected for the re-embed.
    await seed_parsed(db_session, needs_pdf)
    needs_pdf.pdf_status = PdfStatus.FOUND
    await db_session.flush()
    ids = {p.id for p in await stale_embedding_papers(db_session)}
    assert needs_pdf.id in ids
