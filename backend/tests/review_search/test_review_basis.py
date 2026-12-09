"""Adversarial review tests for T44 — the ``|basis=abstract`` embedding-model suffix: every
reader of ``papers.embedding_model`` must cope with it, and the abstract-basis embed must behave
on the edge cases (no abstract, reverse direction, no perpetual staleness)."""

from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.currency import (
    OutputStaleness,
    analysis_output_staleness,
    split_embedding_model,
)
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.schemas.analysis import ClassificationBasis
from paperz.search.backfill import stale_embedding_papers
from tests.test_abstract_basis_support import (
    make_analysis_ctx,
    make_llm,
    make_needs_pdf_paper,
    make_reader,
    seed_parsed,
)
from tests.test_search_support import make_paper, unit

pytestmark = pytest.mark.db


async def _paper_row(db: AsyncSession, paper_id: UUID) -> Paper:
    return (await db.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


async def _embed_state(db: AsyncSession, paper_id: UUID) -> OutputStaleness:
    return (await analysis_output_staleness(db, paper_id, substeps=(AnalysisSubstepName.EMBED,)))[0]


async def test_needs_pdf_paper_without_abstract_embeds_title_only_and_does_not_crash(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(
        db_session,
        title="Title only paper",
        abstract=None,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    llm = make_llm()
    substep = EmbedSubstep(settings_reader=await make_reader(db_session))
    ctx = make_analysis_ctx(db_session, paper.id, llm)
    assert not await substep.is_current(ctx)
    await substep.run_from_abstract(ctx)  # must not raise
    await db_session.flush()
    row = await _paper_row(db_session, paper.id)
    assert row.embedding is not None
    model, basis = split_embedding_model(row.embedding_model)
    assert model == DEFAULT_EMBED_MODEL and basis is ClassificationBasis.ABSTRACT
    assert llm.embedded == ["Title only paper"]  # title only, no crash on the missing abstract
    state = await _embed_state(db_session, paper.id)
    assert state.current  # and not perpetually stale
    assert {p.id for p in await stale_embedding_papers(db_session)} == set()


async def test_full_text_basis_embedding_on_a_parked_paper_is_stale_not_current(
    db_session: AsyncSession,
) -> None:
    """The reverse direction: a parked (no text, no PDF) paper whose embedding was made on the
    full-text basis (plain model, e.g. written before T44) must be selected for an
    abstract-basis re-embed — not treated as current."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    paper.embedding = unit(0)
    paper.embedding_model = DEFAULT_EMBED_MODEL  # plain = full-text basis
    paper.embedding_summary_version = None
    await db_session.flush()
    state = await _embed_state(db_session, paper.id)
    assert not state.current
    assert "no text and no PDF" in (state.reason or "")
    assert paper.id in {p.id for p in await stale_embedding_papers(db_session)}


async def test_label_substep_copes_with_suffixed_model(db_session: AsyncSession) -> None:
    """``label.py`` compares ``paper.embedding_model == embed_model`` — with the
    ``|basis=abstract`` suffix that misses; the sub-step must still work (it re-embeds through
    the LLM cache) and must not corrupt the stored embedding row."""
    from paperz.pipeline.steps.analyze.label import LabelSubstep
    from tests.test_abstract_basis_support import active_prompts

    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    embed = EmbedSubstep(settings_reader=await make_reader(db_session))
    await embed.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))
    await db_session.flush()
    assert split_embedding_model((await _paper_row(db_session, paper.id)).embedding_model)[1] is (
        ClassificationBasis.ABSTRACT
    )

    label = LabelSubstep(
        prompts=await active_prompts(db_session), settings_reader=await make_reader(db_session)
    )
    # No auto-label pools are seeded by ensure_defaults? If there are none the sub-step returns
    # early; either way it must not raise and must not touch the embedding row.
    await label.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))
    await db_session.flush()
    row = await _paper_row(db_session, paper.id)
    model, basis = split_embedding_model(row.embedding_model)
    assert model == DEFAULT_EMBED_MODEL and basis is ClassificationBasis.ABSTRACT
    assert row.embedding is not None


async def test_abstract_basis_redone_from_full_text_after_parse_no_loop(
    db_session: AsyncSession,
) -> None:
    """Parked -> abstract embed (current) -> parse -> stale ("embedded from abstract") ->
    full-text re-embed -> current, and a second analyze run changes nothing (no re-embed loop)."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    substep = EmbedSubstep(settings_reader=await make_reader(db_session))
    await substep.run_from_abstract(make_analysis_ctx(db_session, paper.id, llm))
    await db_session.flush()
    assert (await _embed_state(db_session, paper.id)).current

    await seed_parsed(db_session, paper)
    paper.pdf_status = PdfStatus.FOUND
    await db_session.flush()
    state = await _embed_state(db_session, paper.id)
    assert not state.current and "embedded from abstract" in (state.reason or "")

    llm2 = make_llm()
    substep2 = EmbedSubstep(settings_reader=await make_reader(db_session))
    await substep2.run(make_analysis_ctx(db_session, paper.id, llm2))
    await db_session.flush()
    assert (await _embed_state(db_session, paper.id)).current
    assert split_embedding_model((await _paper_row(db_session, paper.id)).embedding_model)[1] is (
        ClassificationBasis.FULL_TEXT
    )

    # No re-embedding loop: the currency rule says current, so the analyze loop / hook skip it.
    llm3 = make_llm()
    substep3 = EmbedSubstep(settings_reader=await make_reader(db_session))
    assert await substep3.is_current(make_analysis_ctx(db_session, paper.id, llm3))
    assert llm3.embedded == []  # is_current made no LLM call
    assert (await _embed_state(db_session, paper.id)).current
