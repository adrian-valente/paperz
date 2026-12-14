"""Tests for the ``analyze`` step: the orchestrator and sub-steps (classify_type, summarize,
embed) — design §6.5; the sprint plan.

The step runs against the rolled-back ``db_session`` with a
:class:`~paperz.contracts.fakes.FakeLlmClient` (responders produce outputs that validate against
output models), the shipped default templates through
:class:`~paperz.contracts.fakes.InMemoryPromptRepo`, and a static
:class:`~paperz.llm.settings.SettingsReader`. parse outputs (``paper_texts`` /
``paper_sections`` / ``chunks``) are seeded directly, and the default taxonomy through
:func:`~paperz.llm.defaults.ensure_defaults`. No live network, no real LLM.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import (
    ANALYSIS_ORDER,
    AnalysisContext,
    AnalysisSubstep,
    AnalysisSubstepName,
)
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    SectionKind,
)
from paperz.contracts.events import AnalysisProgress
from paperz.contracts.fakes import (
    FakeLlmClient,
    InMemoryPromptRepo,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL, EMBEDDING_DIM, LlmError
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.llm.defaults import ALL_DEFAULT_TEMPLATES, ensure_defaults
from paperz.llm.settings import LlmRuntimeSettings, SettingsReader
from paperz.models.analysis import (
    Chunk,
    PaperClassification,
    PaperSection,
    PaperText,
    PaperType,
    Summary,
)
from paperz.models.analysis import (
    CitationType as CitationTypeModel,
)
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze import AnalyzeStep, default_substeps
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.common import (
    approx_tokens,
    effective_classification,
    latest_summary,
    llm_classification,
    load_active_citation_types,
    load_active_paper_types,
    load_paper,
)
from paperz.pipeline.steps.analyze.embed import EmbedSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from paperz.schemas.llm_outputs import (
    ClassifyTypeOutput,
    SectionNotes,
    SummarizeSectionNotesOutput,
)
from tests.test_label_substep import label_responder

pytestmark = pytest.mark.db

PROMPTS = InMemoryPromptRepo(list(ALL_DEFAULT_TEMPLATES))


class StaticSettingsReader:
    """A ``SettingsReader`` returning a fixed ``LlmRuntimeSettings``."""

    def __init__(self, settings: LlmRuntimeSettings | None = None) -> None:
        self._settings = settings if settings is not None else LlmRuntimeSettings()

    async def load(self) -> LlmRuntimeSettings:
        return self._settings


def make_reader(models: dict[LlmTask, str] | None = None) -> SettingsReader:
    return StaticSettingsReader(LlmRuntimeSettings(models=models or {}))


async def make_paper(db_session: AsyncSession, **kwargs: Any) -> Paper:
    suffix = uuid.uuid4().hex[:8]
    kwargs.setdefault("in_library", True)  # only library papers are processed (L2 model)
    paper = Paper(
        title=kwargs.pop("title", "A test paper"),
        doi=kwargs.pop("doi", f"10.5555/t21a-{suffix}"),
        abstract=kwargs.pop("abstract", "We study a thing."),
        status=kwargs.pop("status", PaperStatus.ANALYZING),
        **kwargs,
    )
    db_session.add(paper)
    await db_session.flush()
    return paper


DEFAULT_SECTIONS: list[tuple[SectionKind, str, str]] = [
    (SectionKind.ABSTRACT, "Abstract", "We study a thing and propose X."),
    (SectionKind.INTRO, "1 Introduction", "Prior work did Y. We propose X instead."),
    (SectionKind.METHODS, "2 Methods", "X works by ..."),
    (SectionKind.RESULTS, "3 Results", "X beats Y by 3 points."),
    (SectionKind.CONCLUSION, "4 Conclusion", "We proposed X and it works."),
]


async def seed_parsed(
    db_session: AsyncSession,
    paper: Paper,
    sections: Sequence[tuple[SectionKind, str, str]] = DEFAULT_SECTIONS,
) -> list[PaperSection]:
    """Seed T20's parse outputs: one ``paper_texts`` row plus the sections."""
    db_session.add(
        PaperText(
            paper_id=paper.id,
            tei_storage_key="tei/ab/cd/paper.xml",
            parsed_at=datetime.now(UTC),
            grobid_version="0.9.1",
        )
    )
    out: list[PaperSection] = []
    for ordinal, (kind, heading, text) in enumerate(sections):
        section = PaperSection(
            paper_id=paper.id, ordinal=ordinal, kind=kind, heading=heading, text=text
        )
        db_session.add(section)
        out.append(section)
    await db_session.flush()
    return out


def make_ctx(
    db_session: AsyncSession, paper_id: uuid.UUID, publisher: RecordingPublisher | None = None
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=publisher or RecordingPublisher(),
    )


def make_step(
    llm: FakeLlmClient,
    *,
    prompts: InMemoryPromptRepo = PROMPTS,
    settings_reader: SettingsReader | None = None,
    substeps: Sequence[AnalysisSubstep] | None = None,
) -> AnalyzeStep:
    return AnalyzeStep(
        llm=llm,
        prompts=prompts,
        settings_reader=settings_reader if settings_reader is not None else make_reader(),
        substeps=substeps,
    )


def classify_responder(primary: str = "method", secondary: Sequence[str] = ()) -> Any:
    def respond(messages: Any, output_model: Any) -> BaseModel:
        return ClassifyTypeOutput(
            primary_type=primary,
            secondary_types=list(secondary),
            confidence=0.9,
            rationale="The abstract proposes a new method X.",
        )

    return respond


def summarize_responder(messages: Any, output_model: Any) -> BaseModel:
    """A valid answer for the dynamic summarize output model: every schema field is nullable, so
    nulls are a legal "not reported" answer."""
    fields_model = output_model.model_fields["fields"].annotation
    answer: BaseModel = output_model(
        tldr="We propose X and evaluate it.",
        contributions=["X"],
        fields={name: None for name in fields_model.model_fields},
    )
    return answer


def notes_responder(messages: Any, output_model: Any) -> BaseModel:
    return SummarizeSectionNotesOutput(
        sections=[
            SectionNotes(ordinal=i, heading=f"Section {i}", notes=[f"note {i}"]) for i in range(10)
        ]
    )


def make_llm(responders: dict[LlmTask, Any] | None = None) -> FakeLlmClient:
    base: dict[LlmTask, Any] = {
        LlmTask.CLASSIFY_TYPE: classify_responder(),
        LlmTask.SUMMARIZE: summarize_responder,
        LlmTask.SUMMARIZE_SECTION_NOTES: notes_responder,
        # one label_paper call per paper since 0022: answer with zero labels
        LlmTask.LABEL_PAPER: label_responder(),
    }
    base.update(responders or {})
    return FakeLlmClient(base)


async def type_by_key(db_session: AsyncSession, key: str) -> PaperType:
    row = (
        await db_session.execute(
            select(PaperType).where(PaperType.key == key, PaperType.active.is_(True))
        )
    ).scalar_one()
    return row


async def test_analyze_runs_substeps_in_order_and_writes_all_outputs(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    sections = await seed_parsed(db_session, paper)
    db_session.add(
        Chunk(paper_id=paper.id, section_id=sections[2].id, ordinal=0, text="X works by ...")
    )
    await db_session.flush()
    llm = make_llm()
    publisher = RecordingPublisher()

    result = await make_step(llm).run(make_ctx(db_session, paper.id, publisher))

    assert result == StepResult.proceed()
    # LLM call order: classify_type, summarize, label (embed returns vectors, no chat call).
    assert [call.task for call in llm.calls] == [
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE,
        LlmTask.LABEL_PAPER,
    ]
    # The summarize call went through the full-text path (short paper).
    summarize_call = llm.calls[1]
    assert "Full text of the paper:" in summarize_call.messages[-1]["content"]
    # --- classification (llm row) --------------------------------------------------------
    method = await type_by_key(db_session, "method")
    row = await llm_classification(db_session, paper.id)
    assert row is not None
    assert row.source is ClassificationSource.LLM
    assert row.primary_type_id == method.id
    assert row.secondary_type_ids == []
    assert row.confidence == 0.9
    assert row.model == DEFAULT_LLM_MODEL
    assert row.paper_type_version == method.version
    assert row.stale is False
    assert row.prompt_version is not None
    assert row.prompt_version.startswith("classify_type@v1|paper_types:")
    # --- summary --------------------------------------------------------------------------
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None
    assert summary.version == 1
    assert summary.primary_type_id == method.id
    assert summary.tldr == "We propose X and evaluate it."
    assert summary.content["contributions"] == ["X"]
    method_fields = set((method.summary_schema or {}).get("properties", {}))
    assert set(summary.content) == method_fields | {"contributions"}
    assert summary.model == DEFAULT_LLM_MODEL
    assert summary.stale is False
    # --- embeddings -----------------------------------------------------------------------
    paper_row = await load_paper(db_session, paper.id)
    assert paper_row.embedding is not None and len(paper_row.embedding) == EMBEDDING_DIM
    assert paper_row.embedding_model == DEFAULT_EMBED_MODEL
    # paper embedding text = title + abstract + tldr
    title = paper.title or ""
    abstract = paper.abstract or ""
    # the label sub-step embeds title + abstract for its candidate ranking first; the embed
    # sub-step's paper embedding carries the tldr
    assert title and title in llm.embedded[0]
    assert abstract and abstract in llm.embedded[0]
    assert any(summary.tldr in e for e in llm.embedded)
    chunk = (await db_session.execute(select(Chunk).where(Chunk.paper_id == paper.id))).scalar_one()
    assert chunk.embedding is not None and chunk.embedding_model == DEFAULT_EMBED_MODEL
    assert chunk.text in llm.embedded
    # --- progress events, one per executed sub-step, in ANALYSIS_ORDER ---------------------
    events = [e for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert [e.substep for e in events] == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.SUMMARIZE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]
    assert all(e.paper_id == paper.id for e in events)


async def test_second_run_skips_current_substeps(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    step = make_step(llm)
    await step.run(make_ctx(db_session, paper.id))
    calls_after_first = len(llm.calls)
    embedded_after_first = len(llm.embedded)
    publisher = RecordingPublisher()

    result = await step.run(make_ctx(db_session, paper.id, publisher))

    assert result == StepResult.proceed()
    assert len(llm.calls) == calls_after_first  # nothing re-ran
    assert len(llm.embedded) == embedded_after_first
    assert publisher.events == []  # no sub-step ran, so no progress events
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None and summary.version == 1


async def test_resume_after_failure_mid_analyze_keeps_done_substeps(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    attempts = {"summarize": 0}

    def flaky_summarize(messages: Any, output_model: Any) -> BaseModel:
        attempts["summarize"] += 1
        if attempts["summarize"] == 1:
            raise LlmError("llm output failed validation twice")
        return summarize_responder(messages, output_model)

    llm = make_llm({LlmTask.SUMMARIZE: flaky_summarize})
    step = make_step(llm)
    with pytest.raises(LlmError, match="summarize"):
        await step.run(make_ctx(db_session, paper.id))
    # classify_type finished before the failure and its row is still there (same transaction).
    # the label sub-step never ran: summarize failed first
    assert [call.task for call in llm.calls] == [LlmTask.CLASSIFY_TYPE, LlmTask.SUMMARIZE]
    assert await llm_classification(db_session, paper.id) is not None
    assert await latest_summary(db_session, paper.id) is None

    result = await step.run(make_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    tasks = [call.task for call in llm.calls]
    # classify_type was current, so it did NOT run again; summarize re-ran, then label ran.
    assert tasks == [
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE,
        LlmTask.SUMMARIZE,
        LlmTask.LABEL_PAPER,
    ]
    assert tasks.count(LlmTask.CLASSIFY_TYPE) == 1
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None and summary.version == 1
    paper_row = await load_paper(db_session, paper.id)
    assert paper_row.embedding is not None


async def test_human_override_is_kept_and_llm_row_still_written(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    observation = await type_by_key(db_session, "observation")
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=observation.id,
            secondary_type_ids=[],
            confidence=None,
            rationale=None,
            source=ClassificationSource.HUMAN,
        )
    )
    await db_session.flush()
    llm = make_llm()  # the LLM says "method"

    await make_step(llm).run(make_ctx(db_session, paper.id))

    # The llm row was written (suggestion) ...
    method = await type_by_key(db_session, "method")
    llm_row = await llm_classification(db_session, paper.id)
    assert llm_row is not None and llm_row.primary_type_id == method.id
    # ... and the human row is untouched.
    human = (
        await db_session.execute(
            select(PaperClassification).where(
                PaperClassification.paper_id == paper.id,
                PaperClassification.source == ClassificationSource.HUMAN,
            )
        )
    ).scalar_one()
    assert human.primary_type_id == observation.id
    assert human.confidence is None and human.rationale is None
    # The effective type (human) drove the summary.
    effective = await effective_classification(db_session, paper.id)
    assert effective is not None and effective.source is ClassificationSource.HUMAN
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None and summary.primary_type_id == observation.id
    observation_fields = set((observation.summary_schema or {}).get("properties", {}))
    assert set(summary.content) == observation_fields | {"contributions"}


async def test_secondary_types_add_their_fields_to_the_summary(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm(
        {LlmTask.CLASSIFY_TYPE: classify_responder(primary="method", secondary=["observation"])}
    )
    captured: list[type[BaseModel]] = []

    def capturing_summarize(messages: Any, output_model: Any) -> BaseModel:
        captured.append(output_model)
        return summarize_responder(messages, output_model)

    llm.responders[LlmTask.SUMMARIZE] = capturing_summarize

    await make_step(llm).run(make_ctx(db_session, paper.id))

    method = await type_by_key(db_session, "method")
    observation = await type_by_key(db_session, "observation")
    row = await llm_classification(db_session, paper.id)
    assert row is not None and row.secondary_type_ids == [observation.id]
    # The dynamic output model was built from the merged schema: the method fields plus the
    # observation type's secondary_fields.
    assert captured, "the summarize call must have happened"
    annotation = captured[0].model_fields["fields"].annotation
    assert annotation is not None
    fields_model = cast("type[BaseModel]", annotation)
    field_names = set(fields_model.model_fields)
    method_fields = set((method.summary_schema or {}).get("properties", {}))
    expected = method_fields | set(observation.secondary_fields)
    assert field_names == expected
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None
    assert set(summary.content) == expected | {"contributions"}


async def test_long_paper_uses_map_reduce(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    # 5 sections of ~300 tokens each: the full text (~1500 tokens) exceeds the 1000-token
    # budget, so the map-reduce path runs; each section fits the group cap (400 tokens), so
    # every section forms its own map call, and the cap is derived from the budget, so no map
    # prompt exceeds it.
    long_sections = [
        (SectionKind.INTRO, "1 Introduction", "intro text " * 100),
        (SectionKind.METHODS, "2 Methods", "methods text " * 100),
        (SectionKind.RESULTS, "3 Results", "results text " * 100),
        (SectionKind.DISCUSSION, "4 Discussion", "discussion text " * 100),
        (SectionKind.CONCLUSION, "5 Conclusion", "conclusion text " * 100),
    ]
    await seed_parsed(db_session, paper, long_sections)
    llm = make_llm()
    substeps: list[Any] = [
        ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()),
        SummarizeSubstep(
            prompts=PROMPTS,
            settings_reader=make_reader(),
            max_input_tokens=1000,
            section_group_tokens=400,
        ),
        EmbedSubstep(settings_reader=make_reader()),
    ]

    result = await make_step(llm, substeps=substeps).run(make_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    tasks = [call.task for call in llm.calls]
    assert tasks.count(LlmTask.SUMMARIZE_SECTION_NOTES) == 5  # one map call per section
    assert tasks.count(LlmTask.SUMMARIZE) == 1  # the final reduce call
    for call in llm.calls:
        if call.task is LlmTask.SUMMARIZE_SECTION_NOTES:
            assert approx_tokens(call.messages[-1]["content"]) <= 1000  # within the budget
    final_call = next(call for call in llm.calls if call.task is LlmTask.SUMMARIZE)
    user_message = final_call.messages[-1]["content"]
    assert "too long for one pass" in user_message  # map-reduce branch of the template
    assert "Full text of the paper:" not in user_message
    assert "note 0" in user_message  # the collected section notes are in the prompt
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None and summary.version == 1


async def test_stale_outputs_are_rerun_and_summary_version_bumps(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    step = make_step(llm)
    await step.run(make_ctx(db_session, paper.id))
    assert len(llm.calls) == 3  # classify_type, summarize, label_paper
    # Mark the outputs stale (what T22's remark_stale does after a taxonomy/prompt edit).
    await db_session.execute(
        update(PaperClassification)
        .where(PaperClassification.paper_id == paper.id)
        .values(stale=True)
    )
    await db_session.execute(update(Summary).where(Summary.paper_id == paper.id).values(stale=True))

    llm2 = make_llm()
    result = await make_step(llm2).run(make_ctx(db_session, paper.id))

    assert result == StepResult.proceed()
    # the stale classification/summary re-ran; the labelling was still current, so no label call
    assert [call.task for call in llm2.calls] == [
        LlmTask.CLASSIFY_TYPE,
        LlmTask.SUMMARIZE,
    ]
    summary = await latest_summary(db_session, paper.id)
    assert summary is not None and summary.version == 2
    row = await llm_classification(db_session, paper.id)
    assert row is not None and row.stale is False


async def test_model_change_makes_classification_not_current(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    await make_step(llm).run(make_ctx(db_session, paper.id))
    assert len(llm.calls) == 3  # classify_type, summarize, label_paper

    # A different model configured for classify_type (llm.models setting): not current anymore.
    other_reader = make_reader({LlmTask.CLASSIFY_TYPE: "mistral/other-model"})
    llm2 = make_llm()
    await make_step(llm2, settings_reader=other_reader).run(make_ctx(db_session, paper.id))
    assert LlmTask.CLASSIFY_TYPE in [call.task for call in llm2.calls]


async def test_needs_pdf_and_unparsed_papers_are_skipped(db_session: AsyncSession) -> None:
    """A paper with no parsed text and no PDF (the state of a parked ``needs_pdf`` paper) gets
    only the abstract-basis attempts — here it has no usable abstract, so the classify_type call
    is skipped, but the T44 embed still runs on the title alone — and no full analysis runs. A
    paper with a PDF but no parsed text is skipped entirely. The positive case (no text + no PDF
    + abstract -> abstract-basis classification) lives in ``test_abstract_basis_analyze``. The
    branch is keyed on the paper's text/PDF state, not on ``status``, so it also fires through
    the real runner (in-step ``analyzing``)."""
    await ensure_defaults(db_session)
    needs_pdf = await make_paper(db_session, status=PaperStatus.NEEDS_PDF, abstract=None)
    unparsed = await make_paper(
        db_session, status=PaperStatus.ANALYZING, pdf_status=PdfStatus.FOUND
    )
    llm = make_llm()
    publisher = RecordingPublisher()
    step = make_step(llm)

    result1 = await step.run(make_ctx(db_session, needs_pdf.id, publisher))
    result2 = await step.run(make_ctx(db_session, unparsed.id, publisher))

    assert result1 == StepResult.proceed()
    assert result2 == StepResult.proceed()
    # classify_type skips (no usable abstract), but the label sub-step runs from the title
    # alone (one labelling per paper) and the T44 abstract-basis paper embedding of the title
    # ran for the no-text-no-PDF paper; the unparsed-with-PDF paper was skipped entirely.
    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    assert len(llm.embedded) == 2
    events = [e for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert [e.substep for e in events] == [
        AnalysisSubstepName.CLASSIFY_TYPE.value,
        AnalysisSubstepName.LABEL.value,
        AnalysisSubstepName.EMBED.value,
    ]
    assert events[0].paper_id == needs_pdf.id
    assert await llm_classification(db_session, needs_pdf.id) is None
    assert await llm_classification(db_session, unparsed.id) is None


async def test_llm_error_fails_the_step_with_a_clear_message(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)

    def bad(messages: Any, output_model: Any) -> BaseModel:
        raise LlmError("llm output for task classify_type failed validation twice")

    llm = make_llm({LlmTask.CLASSIFY_TYPE: bad})
    with pytest.raises(LlmError, match=r"analyze sub-step classify_type failed.*validation twice"):
        await make_step(llm).run(make_ctx(db_session, paper.id))


async def test_embed_refreshes_only_null_or_model_mismatched_chunks(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    sections = await seed_parsed(db_session, paper)
    fresh_vector = [0.5] * EMBEDDING_DIM
    stale_vector = [0.25] * EMBEDDING_DIM
    db_session.add(
        Chunk(
            paper_id=paper.id,
            section_id=sections[1].id,
            ordinal=0,
            text="current chunk",
            embedding=fresh_vector,
            embedding_model=DEFAULT_EMBED_MODEL,
        )
    )
    db_session.add(
        Chunk(paper_id=paper.id, section_id=sections[2].id, ordinal=1, text="null chunk")
    )
    db_session.add(
        Chunk(
            paper_id=paper.id,
            section_id=sections[3].id,
            ordinal=2,
            text="old model chunk",
            embedding=stale_vector,
            embedding_model="some/old-embed-model",
        )
    )
    await db_session.flush()
    llm = make_llm()

    await make_step(llm).run(make_ctx(db_session, paper.id))

    # embedded: the label sub-step's paper embedding (candidate ranking), the embed sub-step's
    # paper embedding, then exactly the two stale chunks.
    assert llm.embedded[2:] == ["null chunk", "old model chunk"]
    chunks = (
        (
            await db_session.execute(
                select(Chunk).where(Chunk.paper_id == paper.id).order_by(Chunk.ordinal)
            )
        )
        .scalars()
        .all()
    )
    assert chunks[0].embedding == fresh_vector  # untouched
    assert chunks[0].embedding_model == DEFAULT_EMBED_MODEL
    assert chunks[1].embedding is not None and chunks[1].embedding_model == DEFAULT_EMBED_MODEL
    assert chunks[2].embedding is not None and chunks[2].embedding_model == DEFAULT_EMBED_MODEL
    assert chunks[2].embedding != stale_vector


async def test_rerun_after_resummarize_recomputes_the_paper_embedding(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    await make_step(llm).run(make_ctx(db_session, paper.id))
    first_embedding = (await load_paper(db_session, paper.id)).embedding
    assert first_embedding is not None
    # A taxonomy edit marks the summary stale; re-running re-summarizes (new tldr) and must
    # recompute the paper embedding (summarize cleared it).
    await db_session.execute(update(Summary).where(Summary.paper_id == paper.id).values(stale=True))
    llm2 = make_llm()
    await make_step(llm2).run(make_ctx(db_session, paper.id))
    paper_row = await load_paper(db_session, paper.id)
    assert paper_row.embedding is not None
    # The embed sub-step ran again (the re-summarize cleared the paper embedding) and re-embedded
    # the paper from title + abstract + the new tldr.
    assert llm2.embedded
    title = paper.title or ""
    abstract = paper.abstract or ""
    assert any(title in text and abstract in text for text in llm2.embedded)


class RecordingSubstep:
    """A minimal ``AnalysisSubstep`` recording whether it ran (stands in for T21b's sub-steps)."""

    def __init__(self, name: AnalysisSubstepName, *, current: bool = False) -> None:
        self.name = name
        self._current = current
        self.ran = 0

    async def is_current(self, ctx: AnalysisContext) -> bool:
        return self._current

    async def run(self, ctx: AnalysisContext) -> None:
        self.ran += 1


async def test_orchestrator_orders_substeps_by_analysis_order_and_skips_current(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)
    llm = make_llm()
    # All five sub-steps, injected out of order on purpose (the orchestrator must sort by
    # ANALYSIS_ORDER); the artifacts one is already current and must be skipped.
    citations = RecordingSubstep(AnalysisSubstepName.CLASSIFY_CITATIONS)
    artifacts = RecordingSubstep(AnalysisSubstepName.EXTRACT_ARTIFACTS, current=True)
    substeps: list[AnalysisSubstep] = [
        EmbedSubstep(settings_reader=make_reader()),
        citations,
        SummarizeSubstep(prompts=PROMPTS, settings_reader=make_reader()),
        ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()),
        artifacts,
    ]
    publisher = RecordingPublisher()

    result = await make_step(llm, substeps=substeps).run(make_ctx(db_session, paper.id, publisher))

    assert result == StepResult.proceed()
    assert citations.ran == 1
    assert artifacts.ran == 0  # is_current: skipped, no event
    events = [e.substep for e in publisher.events if isinstance(e, AnalysisProgress)]
    assert events == ["classify_type", "summarize", "classify_citations", "embed"]


def test_default_substeps_cover_the_full_analysis_order() -> None:
    """The default sub-step list is the full ``ANALYSIS_ORDER`` (T21a's three + T21b's two + T32's
    ``label``)."""
    substeps = default_substeps(prompts=PROMPTS, settings_reader=make_reader())
    assert [substep.name for substep in substeps] == list(ANALYSIS_ORDER)


async def test_paper_embedding_falls_back_to_the_abstract_section(
    db_session: AsyncSession,
) -> None:
    """Nit: a parsed-only paper (``papers.abstract`` NULL) still gets a full paper embedding —
    the abstract falls back to the parsed abstract section, like the prompts do."""
    await ensure_defaults(db_session)
    paper = await make_paper(db_session, abstract=None)
    sections = await seed_parsed(db_session, paper)
    abstract_text = next(s.text for s in sections if s.kind is SectionKind.ABSTRACT)
    llm = make_llm()

    await make_step(llm).run(make_ctx(db_session, paper.id))

    assert llm.embedded, "the embed sub-step ran"
    # the label sub-step embeds title + abstract first (candidate ranking); the embed sub-step's
    # paper embedding carries the section abstract
    assert any(abstract_text in e for e in llm.embedded)
    assert any((paper.title or "") in e for e in llm.embedded)


# --- taxonomy-enum output models (structured output cannot produce unknown keys) ---------------


async def test_classify_type_output_model_enum_is_the_active_keys(
    db_session: AsyncSession,
) -> None:
    """The per-call classify_type output model carries the active paper-type keys as a Literal
    enum in the generated JSON schema; a deactivated key is not in the enum."""
    from sqlalchemy import update as _update

    from paperz.models.analysis import CitationType as _CitationType  # noqa: F401
    from paperz.schemas.llm_outputs import (
        classify_citations_output_model,
        classify_type_output_model,
    )

    await ensure_defaults(db_session)
    types = await load_active_paper_types(db_session)
    keys = [t.key for t in types]
    model = classify_type_output_model(keys)
    schema = model.model_json_schema()
    assert set(schema["properties"]["primary_type"]["enum"]) == set(keys)
    assert set(schema["properties"]["secondary_types"]["items"]["enum"]) == set(keys)
    # strict-mode compatible: extra fields forbidden, everything required
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"primary_type", "secondary_types", "confidence", "rationale"}
    # an unknown key cannot validate
    with pytest.raises(ValidationError):
        model.model_validate(
            {
                "primary_type": "not_a_type",
                "secondary_types": [],
                "confidence": 0.5,
                "rationale": "x",
            }
        )

    # Deactivate one key: it disappears from the enum of the next call's model.
    await db_session.execute(
        _update(PaperType).where(PaperType.key == "opinion").values(active=False)
    )
    await db_session.flush()
    keys_after = [t.key for t in await load_active_paper_types(db_session)]
    assert "opinion" not in keys_after
    schema_after = classify_type_output_model(keys_after).model_json_schema()
    assert "opinion" not in schema_after["properties"]["primary_type"]["enum"]

    # Same for the citation-type enum on each edge's types list.
    citation_types = await load_active_citation_types(db_session)
    cit_model = classify_citations_output_model([t.key for t in citation_types])
    edge_schema = cit_model.model_json_schema()["$defs"]["CitationEdgeClassification"]
    assert set(edge_schema["properties"]["types"]["items"]["enum"]) == {
        t.key for t in citation_types
    }
    await db_session.execute(
        _update(CitationTypeModel)
        .where(CitationTypeModel.key == "contradicts")
        .values(active=False)
    )
    await db_session.flush()
    cit_keys_after = [t.key for t in await load_active_citation_types(db_session)]
    assert "contradicts" not in cit_keys_after
    edge_schema_after = classify_citations_output_model(cit_keys_after).model_json_schema()[
        "$defs"
    ]["CitationEdgeClassification"]
    assert "contradicts" not in edge_schema_after["properties"]["types"]["items"]["enum"]


def test_mock_llm_answers_validate_against_the_enum_models() -> None:
    """The E2E mock LLM picks enum values deterministically (inline ``enum`` and ``$defs``/``anyOf``
    alike), so its answers validate against the enum-constrained models."""
    from paperz.devtools.mock_llm import generate_from_schema
    from paperz.schemas.llm_outputs import (
        ExtractArtifactsOutput,
        LlmArtifactKind,
        classify_citations_output_model,
        classify_type_output_model,
    )

    keys = ["method", "observation", "review"]
    type_model = classify_type_output_model(keys)
    for i in range(5):
        answer = generate_from_schema(type_model.model_json_schema(), seed=f"seed{i}")
        parsed = cast("Any", type_model.model_validate(answer))
        assert parsed.primary_type in keys
        assert all(k in keys for k in parsed.secondary_types)

    cit_model = classify_citations_output_model(["uses_method", "background"])
    answer = generate_from_schema(cit_model.model_json_schema(), seed="cit")
    parsed = cast("Any", cit_model.model_validate(answer))
    assert all(t in {"uses_method", "background"} for e in parsed.edges for t in e.types)

    # extract_artifacts: the kind is a StrEnum in $defs — the mock resolves it and picks a member.
    artifacts_schema = ExtractArtifactsOutput.model_json_schema()
    answer = generate_from_schema(artifacts_schema, seed="art")
    parsed = cast("Any", ExtractArtifactsOutput.model_validate(answer))
    assert all(a.kind in set(LlmArtifactKind) for a in parsed.artifacts)


class _NonValidatingLlmClient:
    """A ``LlmClient`` stand-in that returns the responder's output WITHOUT validating it against
    the output model, so the sub-step's server-side backstop is exercised."""

    def __init__(self, responders: dict[LlmTask, Any]) -> None:
        self._responders = responders

    async def complete_structured(
        self,
        *,
        task: LlmTask,
        messages: Any,
        output_model: Any,
        prompt_version: str,
        paper_id: Any = None,
        label_id: Any = None,
    ) -> Any:
        from paperz.contracts.llm import LlmResult, LlmUsage

        responder = self._responders[task]
        raw = responder(messages, output_model) if callable(responder) else responder
        return LlmResult(
            output=raw,
            usage=LlmUsage(model=DEFAULT_LLM_MODEL, input_tokens=1, output_tokens=1, cost_usd=0.0),
        )

    async def embed(self, texts: Any, *, paper_id: Any = None) -> Any:
        raise NotImplementedError


async def test_classify_type_backstop_drops_unknown_secondary_and_fails_unknown_primary(
    db_session: AsyncSession,
) -> None:
    """Backstop for non-enforcing clients: an unknown secondary key is dropped, an unknown primary
    key fails with a clear LlmError (the per-call enum model already prevents both for conforming
    providers)."""
    from typing import cast

    from paperz.contracts.llm import LlmClient
    from paperz.schemas.llm_outputs import ClassifyTypeOutput

    await ensure_defaults(db_session)
    paper = await make_paper(db_session)
    await seed_parsed(db_session, paper)

    # unknown secondary dropped, known one kept
    stub = _NonValidatingLlmClient(
        {
            LlmTask.CLASSIFY_TYPE: ClassifyTypeOutput(
                primary_type="method",
                secondary_types=["observation", "not_a_type"],
                confidence=0.9,
                rationale="r",
            )
        }
    )
    await ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()).run(
        _analysis_ctx(db_session, paper.id, cast("LlmClient", stub))
    )
    row = await llm_classification(db_session, paper.id)
    assert row is not None
    observation = await type_by_key(db_session, "observation")
    assert row.secondary_type_ids == [observation.id]  # "not_a_type" dropped

    # unknown primary -> LlmError
    stub2 = _NonValidatingLlmClient(
        {
            LlmTask.CLASSIFY_TYPE: ClassifyTypeOutput(
                primary_type="not_a_type",
                secondary_types=[],
                confidence=0.9,
                rationale="r",
            )
        }
    )
    with pytest.raises(LlmError, match="unknown primary paper type"):
        await ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()).run(
            _analysis_ctx(db_session, paper.id, cast("LlmClient", stub2))
        )


def _analysis_ctx(db_session: AsyncSession, paper_id: uuid.UUID, llm: Any) -> Any:
    from paperz.contracts.analysis import AnalysisContext

    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=db_session,
        llm=llm,
        publish=RecordingPublisher(),
    )
