"""Review tests: the analyze-on-``needs_pdf`` backfill driven through the REAL runner.

The U2 task says: "Make the analyze step, when it meets a ``needs_pdf`` paper (a reprocess of
``analyze``), run only this abstract classification ... so the user can backfill existing
``needs_pdf`` papers with a bulk reprocess of ``analyze``."

The U2 unit tests call ``AnalyzeStep.run`` directly with a hand-made ``StepContext`` whose paper
still has ``status = needs_pdf``. In production the runner (:class:`paperz.pipeline.base.Pipeline`)
runs ``_begin_step`` first, which commits ``paper.status = STEP_PAPER_STATUS[analyze]``
(``analyzing``) in its own transaction *before* ``_execute_step`` opens the step's transaction and
calls ``step.run(ctx)``. So inside the real step the paper never has ``status = needs_pdf``, and the
``if paper.status == PaperStatus.NEEDS_PDF`` branch in ``AnalyzeStep.run`` is unreachable: the
step falls through to the "no parsed text" branch and returns ``proceed`` without classifying.

These tests drive a reprocess item (``steps = [analyze]``) through the real ``Dispatcher`` +
``Pipeline`` and assert the abstract-basis classification row is written.

Expected: FAIL against the current implementation (no classification row is written).
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask, PaperStatus, PdfStatus, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import PIPELINE_ORDER, StepName
from paperz.llm.defaults import ensure_defaults
from paperz.llm.pg_repos import PgPromptRepo
from paperz.llm.settings import DbSettingsReader
from paperz.models.papers import Paper
from paperz.pipeline.base import NoopStep, Pipeline
from paperz.pipeline.steps.analyze import AnalyzeStep
from paperz.pipeline.steps.analyze.common import llm_classification
from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.schemas.analysis import ClassificationBasis
from tests.test_abstract_basis_support import LONG_ABSTRACT, classify_responder, make_llm
from tests.test_queue_support import db_sm as db_sm  # fixture re-export
from tests.test_queue_support import get_item, get_paper, make_item

pytestmark = pytest.mark.db

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.05,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


async def _claim_and_run(
    db_sm: async_sessionmaker[AsyncSession], pipeline: Pipeline
) -> QueueItemState:
    dispatcher = Dispatcher(db_sm, pipeline, NO_BACKOFF)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    return await dispatcher.process_claimed(item_id)


async def test_reprocess_analyze_on_parked_paper_via_real_runner_writes_abstract_classification(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A parked ``needs_pdf`` paper with an abstract, reprocessed with ``steps = ["analyze"]``
    through the real dispatcher + runner, must end up with an abstract-basis ``llm``
    classification row (the U2 backfill)."""
    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Recurrent neural networks as versatile tools of neuroscience research",
            doi="10.5555/rv-u2-parked",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.NEEDS_PDF,
            pdf_status=PdfStatus.NOT_FOUND,
            last_completed_step=StepName.PDF_SEARCH,
        )
        session.add(paper)
        await session.flush()
        item = await make_item(
            session,
            paper,
            state=QueueItemState.QUEUED,
            kind=QueueItemKind.REPROCESS,
            priority=80,
            start_step=StepName.ANALYZE,
            steps=[StepName.ANALYZE],
        )
        paper_id, item_id = paper.id, item.id

    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("opinion")})
    analyze = AnalyzeStep(
        llm=llm, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )
    steps: dict[StepName, object] = {name: NoopStep(name) for name in PIPELINE_ORDER}
    steps[StepName.ANALYZE] = analyze
    result = await _claim_and_run(db_sm, Pipeline(steps))  # type: ignore[arg-type]

    async with db_sm() as session:
        row = await llm_classification(session, paper_id)
        paper_after = await get_paper(session, paper_id)
        item_after = await get_item(session, item_id)
    # Evidence for the review: what actually happened through the real runner.
    print(f"runner result={result} item_state={item_after.state} paper_status={paper_after.status}")
    print(f"llm calls={[c.task for c in llm.calls]} classification_row={row}")

    assert result is QueueItemState.DONE
    assert row is not None, (
        "no classification row: AnalyzeStep never saw status=needs_pdf through the real runner "
        "(_begin_step commits status=analyzing before the step body runs), so the U2 backfill "
        "branch is dead in production"
    )
    assert row.prompt_version is not None
    assert basis_of_prompt_version(row.prompt_version) is ClassificationBasis.ABSTRACT
    # The parked paper must not be flipped to a terminal "ready" state by the backfill run.
    assert paper_after.status is PaperStatus.NEEDS_PDF


async def test_currency_rule_flips_basis_while_step_runs(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """Mechanism behind the dead branch: while the analyze step runs, the paper's status is the
    in-step ``analyzing`` (not ``needs_pdf``), so the shared currency rule expects the FULL-TEXT
    basis — disagreeing with the API reader, which (paper idle/parked) expects the ABSTRACT basis
    and calls the same row current. This documents the API-vs-step disagreement the status-keyed
    rule creates during step execution."""
    from paperz.contracts.analysis import AnalysisSubstepName
    from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
    from tests.test_abstract_basis_support import build_substep, make_analysis_ctx

    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Parked opinion piece",
            doi="10.5555/rv-u2-currency",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.NEEDS_PDF,
            pdf_status=PdfStatus.NOT_FOUND,
        )
        session.add(paper)
        await session.flush()
        paper_id = paper.id

    # Write the abstract-basis row (what the pdf_search hook writes before parking).
    async with db_sm() as session, session.begin():
        substep = await build_substep(session)
        await substep.run_from_abstract(make_analysis_ctx(session, paper_id, make_llm()))

    # Idle/parked: the API reader says the abstract-basis row is current.
    async with db_sm() as session, session.begin():
        states = await analysis_output_staleness(
            session, paper_id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
        )
        assert states[0].exists is True and states[0].current is True

    # Simulate what the runner's _begin_step commits before AnalyzeStep.run executes:
    # paper.status becomes the in-step "analyzing".
    async with db_sm() as session, session.begin():
        paper = await get_paper(session, paper_id)
        paper.status = PaperStatus.ANALYZING
        await session.flush()

    # During the step the same rule now expects the full-text basis: the row reads stale.
    async with db_sm() as session, session.begin():
        states = await analysis_output_staleness(
            session, paper_id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
        )
        assert states[0].exists is True
        assert states[0].current is False
        assert states[0].reason is not None and "classified from abstract" in states[0].reason


async def test_park_then_upload_parse_analyze_reclassifies_from_full_text_via_real_runner(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """The headline U2 lifecycle through the real runner: a paper parked as ``needs_pdf`` with an
    abstract-basis classification gets a PDF uploaded (``resume_after_pdf``, start_step ``parse``),
    the parse step writes the parsed text, and the analyze step re-classifies from the FULL TEXT
    (plain composite ``prompt_version``, no basis part)."""
    from paperz.contracts.pipeline import StepContext, StepResult
    from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
    from tests.test_abstract_basis_support import build_substep, make_analysis_ctx, seed_parsed

    async with db_sm() as session, session.begin():
        await ensure_defaults(session)
        paper = Paper(
            title="Parked opinion piece that later gets a PDF",
            doi="10.5555/rv-u2-lifecycle",
            abstract=LONG_ABSTRACT,
            status=PaperStatus.NEEDS_PDF,
            pdf_status=PdfStatus.NOT_FOUND,
            last_completed_step=StepName.PDF_SEARCH,
        )
        session.add(paper)
        await session.flush()
        paper_id = paper.id
        # What the pdf_search hook wrote before parking.
        substep = await build_substep(session)
        await substep.run_from_abstract(make_analysis_ctx(session, paper_id, make_llm()))
        item = await make_item(
            session,
            paper,
            state=QueueItemState.QUEUED,
            kind=QueueItemKind.RESUME_AFTER_PDF,
            priority=90,
            start_step=StepName.PARSE,
        )
        item_id = item.id

    async with db_sm() as session, session.begin():
        row = await llm_classification(session, paper_id)
        assert row is not None and row.prompt_version is not None
        assert row.prompt_version.endswith("|basis=abstract")

    # The user uploads a PDF: pdf_status flips to uploaded, the parked item is reactivated.
    async with db_sm() as session, session.begin():
        paper = await get_paper(session, paper_id)
        paper.pdf_status = PdfStatus.UPLOADED

    class FakeParseStep:
        name = StepName.PARSE

        async def run(self, ctx: StepContext) -> StepResult:
            paper = await get_paper(ctx.session, ctx.paper_id)
            await seed_parsed(ctx.session, paper)
            return StepResult.proceed()

    llm = make_llm({LlmTask.CLASSIFY_TYPE: classify_responder("theory")})
    analyze = AnalyzeStep(
        llm=llm, prompts=PgPromptRepo(db_sm), settings_reader=DbSettingsReader(db_sm)
    )
    steps: dict[StepName, object] = {name: NoopStep(name) for name in PIPELINE_ORDER}
    steps[StepName.PARSE] = FakeParseStep()
    steps[StepName.ANALYZE] = analyze
    result = await _claim_and_run(db_sm, Pipeline(steps))  # type: ignore[arg-type]

    async with db_sm() as session:
        row = await llm_classification(session, paper_id)
        paper_after = await get_paper(session, paper_id)
        item_after = await get_item(session, item_id)
        states = await analysis_output_staleness(
            session, paper_id, substeps=(AnalysisSubstepName.CLASSIFY_TYPE,)
        )
    print(f"runner result={result} item_state={item_after.state} paper_status={paper_after.status}")
    classify_calls = [c for c in llm.calls if c.task is LlmTask.CLASSIFY_TYPE]
    assert row is not None
    print(f"classify calls={[(c.prompt_version) for c in classify_calls]} row={row.prompt_version}")

    assert result is QueueItemState.DONE
    assert len(classify_calls) == 1
    assert classify_calls[0].prompt_version is not None
    assert "basis=" not in classify_calls[0].prompt_version, (
        "after the PDF upload + parse, analyze must re-classify from the full text"
    )
    assert row is not None and row.prompt_version == classify_calls[0].prompt_version
    assert basis_of_prompt_version(row.prompt_version) is ClassificationBasis.FULL_TEXT
    assert states[0].current is True
