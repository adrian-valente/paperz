"""Tests for the ``analyze`` step on a parked (``needs_pdf``) paper runs only the abstract-basis
sub-steps (classification, labelling, and since then the paper embedding).

A reprocess of ``analyze`` that meets a ``needs_pdf`` paper (a bulk backfill of the existing
library) runs just the abstract-basis sub-steps' paths (classify_type, and since then the paper
embedding) — summaries, citation types, artifacts and chunk embeddings still need the parsed
text and stay out of scope. When the paper later gets a PDF (upload + parse), the currency rule
marks the abstract-basis rows out of date and the normal analyze run redoes them from the full
text. Human overrides are never touched.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus, PdfStatus
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.contracts.llm import LlmError, LlmUnavailable
from paperz.contracts.pipeline import StepResult
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperClassification, PaperType
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.common import latest_summary, llm_classification
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    basis_of_prompt_version,
)
from paperz.schemas.analysis import ClassificationBasis
from tests.test_abstract_basis_support import (
    active_prompts,
    classify_responder,
    make_llm,
    make_needs_pdf_paper,
    make_reader,
    make_step_ctx,
    seed_parsed,
)

pytestmark = pytest.mark.db


async def build_analyze_step(db: AsyncSession, llm: FakeLlmClient) -> AnalyzeStep:
    """The default orchestrator (all five sub-steps) wired like production: prompts and settings
    reader resolved against ``db``."""
    return AnalyzeStep(
        llm=llm, prompts=await active_prompts(db), settings_reader=await make_reader(db)
    )


async def test_analyze_branch_is_runner_independent_of_status(
    db_session: AsyncSession,
) -> None:
    """The abstract-only branch keys on "no parsed text and no PDF", not on ``paper.status``:
    through the real runner the paper carries the in-step status (``analyzing``) when
    ``AnalyzeStep.run`` executes (``_begin_step`` committed it before the step body), so a
    parked paper must still be recognized here — a reprocess of ``analyze`` on it writes the
    abstract-basis classification."""
    await ensure_defaults(db_session)
    # In-step status, no paper_texts, pdf_status not_found, no pdf artifact — exactly what the
    # runner presents for a parked paper mid-run.
    paper = await make_needs_pdf_paper(db_session, status=PaperStatus.ANALYZING)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    step = await build_analyze_step(db_session, llm)

    result = await step.run(make_step_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    row = await llm_classification(db_session, paper.id)
    assert row is not None and row.prompt_version is not None
    assert row.prompt_version.endswith("|basis=abstract")
    assert await latest_summary(db_session, paper.id) is None


async def test_analyze_on_needs_pdf_runs_only_abstract_basis_substeps(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    publisher = RecordingPublisher()
    step = await build_analyze_step(db_session, llm)

    result = await step.run(make_step_ctx(db_session, paper.id, publisher))

    assert result == StepResult.proceed()
    # Only the abstract-basis sub-steps ran — classify_type (chat call) and embed (the abstract
    # paper embedding, T44); no summarize calls.
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.LABEL_PAPER]
    assert len(llm.embedded) == 2  # the label candidate ranking + the abstract-basis embedding
    call = llm.calls[0]
    assert call.prompt_version is not None and call.prompt_version.endswith("|basis=abstract")
    row = await llm_classification(db_session, paper.id)
    assert row is not None
    assert row.prompt_version == call.prompt_version
    assert basis_of_prompt_version(row.prompt_version) is ClassificationBasis.ABSTRACT
    # No other analysis output was produced.
    assert await latest_summary(db_session, paper.id) is None
    # The paper stays parked; the classify_type and embed progress events were published.
    events = [e for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert [e.substep for e in events] == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]
    paper_row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert paper_row.status == PaperStatus.NEEDS_PDF


async def test_analyze_on_needs_pdf_skips_when_abstract_row_is_current(
    db_session: AsyncSession,
) -> None:
    """The currency rule treats a needs_pdf paper's abstract-basis row at the current
    prompt/taxonomy/model as current, so a second run does nothing (bulk reprocess is cheap)."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    step = await build_analyze_step(db_session, llm)
    await step.run(make_step_ctx(db_session, paper.id))
    assert len(llm.calls) == 2  # classify_type + label_paper (one call per paper)

    llm2 = make_llm()
    publisher = RecordingPublisher()
    result = await (await build_analyze_step(db_session, llm2)).run(
        make_step_ctx(db_session, paper.id, publisher)
    )

    assert result == StepResult.proceed()
    # The abstract-basis classification AND embedding are current, so nothing re-runs.
    assert llm2.calls == [] and llm2.embedded == []
    assert publisher.events == []
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    assert states[0].exists and states[0].current and states[0].reason is None


async def test_analyze_on_needs_pdf_without_abstract_does_nothing(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session, abstract=None)
    llm = make_llm()
    step = await build_analyze_step(db_session, llm)

    result = await step.run(make_step_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    assert [call.task for call in llm.calls] == [
        LlmTask.LABEL_PAPER
    ]  # label runs from the title alone
    assert await llm_classification(db_session, paper.id) is None


async def test_analyze_on_needs_pdf_propagates_llm_unavailable(
    db_session: AsyncSession,
) -> None:
    """``LlmUnavailable`` propagates so the runner defers the item (no attempt consumed)."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm()
    llm.unavailable = 1
    step = await build_analyze_step(db_session, llm)

    with pytest.raises(LlmUnavailable):
        await step.run(make_step_ctx(db_session, paper.id))
    assert await llm_classification(db_session, paper.id) is None


async def test_analyze_on_needs_pdf_llm_error_fails_with_clear_message(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)

    def bad(messages: object, output_model: object) -> None:
        raise LlmError("llm output for task classify_type failed validation twice")

    llm = make_llm({LlmTask.CLASSIFY_TYPE: bad})
    step = await build_analyze_step(db_session, llm)

    with pytest.raises(LlmError, match=r"analyze sub-step classify_type failed.*validation twice"):
        await step.run(make_step_ctx(db_session, paper.id))


async def test_analyze_on_needs_pdf_never_touches_human_override(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    review = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "review", PaperType.active.is_(True))
        )
    ).scalar_one()
    human = PaperClassification(
        paper_id=paper.id,
        primary_type_id=review.id,
        secondary_type_ids=[],
        confidence=1.0,
        rationale="Curated by hand.",
        source=ClassificationSource.HUMAN,
        paper_type_version=review.version,
    )
    db_session.add(human)
    await db_session.flush()
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    step = await build_analyze_step(db_session, llm)

    result = await step.run(make_step_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    # The LLM row was written next to the human row (as the suggestion)...
    llm_row = await llm_classification(db_session, paper.id)
    assert llm_row is not None and llm_row.prompt_version is not None
    assert llm_row.prompt_version.endswith("|basis=abstract")
    # ...and the human row is untouched.
    refreshed = (
        await db_session.execute(
            select(PaperClassification).where(
                PaperClassification.paper_id == paper.id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one()
    assert refreshed.primary_type_id == review.id
    assert refreshed.rationale == "Curated by hand."
    assert refreshed.prompt_version is None
    assert refreshed.stale is False


async def test_after_pdf_upload_and_parse_analyze_reclassifies_from_full_text(
    db_session: AsyncSession,
) -> None:
    """The full U2 lifecycle: park with an abstract-basis classification → upload a PDF → parse →
    the abstract-basis row is no longer current (reason "classified from abstract") → the normal
    analyze run re-classifies from the full text (plain prompt version, no basis part)."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    step = await build_analyze_step(db_session, llm)
    await step.run(make_step_ctx(db_session, paper.id))
    abstract_row = await llm_classification(db_session, paper.id)
    assert abstract_row is not None and abstract_row.prompt_version is not None
    assert abstract_row.prompt_version.endswith("|basis=abstract")

    # The user uploads a PDF; resume_after_pdf parses it (T20) and the paper becomes ready.
    await seed_parsed(db_session, paper)
    paper.status = PaperStatus.READY
    paper.pdf_status = PdfStatus.UPLOADED
    await db_session.flush()

    # Currency: the abstract-basis row is NOT current for a paper with parsed text anymore.
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    assert states[0].exists is True and states[0].current is False
    assert states[0].reason is not None and "classified from abstract" in states[0].reason

    # The normal analyze run re-classifies from the full text.
    llm2 = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("theory")})
    result = await (await build_analyze_step(db_session, llm2)).run(
        make_step_ctx(db_session, paper.id)
    )

    assert result == StepResult.proceed()
    assert LlmTask.CLASSIFY_TYPE in [call.task for call in llm2.calls]
    full_text_call = next(call for call in llm2.calls if call.task is LlmTask.CLASSIFY_TYPE)
    assert "basis=" not in (full_text_call.prompt_version or "")
    # The prompt carried the section text this time.
    user_message = full_text_call.messages[-1]["content"]
    assert "Prior work did Y" in user_message
    assert "X works by" not in user_message  # only intro+conclusion are sent, not every section
    row = await llm_classification(db_session, paper.id)
    assert row is not None and row.prompt_version == full_text_call.prompt_version
    assert basis_of_prompt_version(row.prompt_version) is ClassificationBasis.FULL_TEXT
    theory = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == "theory", PaperType.active.is_(True))
        )
    ).scalar_one()
    assert row.primary_type_id == theory.id
    # Now current again under the full-text basis.
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
    )
    assert states[0].current is True
    # And the rest of the analysis ran too (parsed paper, full orchestrator).
    assert await latest_summary(db_session, paper.id) is not None
