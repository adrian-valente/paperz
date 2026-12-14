"""Shared helpers for the U2 tests (abstract-basis classification of ``needs_pdf`` papers).

The U2 behavior under test: ``pdf_search`` runs an injected hook right before parking a paper as
``needs_pdf``, which classifies the type from the title + abstract (the ``classify_type``
sub-step's abstract path, basis recorded as ``|basis=abstract`` in the row's composite
``prompt_version``); the ``analyze`` step does the same when it meets a parked paper; the
currency rule treats that row as current for a parked paper and out of date for any other paper.

All tests run against the rolled-back ``db_session`` (or the API's ``db``) with
:class:`~paperz.contracts.fakes.FakeLlmClient` responders — no live network, no real LLM. The
prompt repo is built from the DB's active ``prompt_templates`` rows so the versions the sub-steps
write match what the API's session-based currency rule computes.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models
from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import LlmTask, PaperStatus, PdfStatus, QueueItemKind, SectionKind
from paperz.contracts.fakes import (
    FakeLlmClient,
    InMemoryPromptRepo,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.llm import LlmClient
from paperz.contracts.llm import PromptTemplate as ContractPromptTemplate
from paperz.contracts.pipeline import StepContext
from paperz.llm.defaults import DEFAULT_PROMPT_TEMPLATES
from paperz.llm.settings import LlmRuntimeSettings, SettingsReader
from paperz.models.analysis import PaperSection, PaperText
from paperz.models.llm import PromptTemplate
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.schemas.llm_outputs import (
    ClassifyTypeOutput,
    SectionNotes,
    SummarizeSectionNotesOutput,
)

#: A realistic abstract (well above ``ABSTRACT_MIN_CHARS``) — e.g. an opinion piece like
#: Barak 2017 that parks as ``needs_pdf``.
LONG_ABSTRACT = (
    "Recurrent neural networks are versatile tools for neuroscience research: they can model "
    "temporal dynamics of neural recordings, generate hypotheses about computation in the brain, "
    "and interface with experiments. We argue that their role should be understood as tools for "
    "theory building rather than as models of specific brain mechanisms, and discuss how to use "
    "them responsibly."
)


def classify_responder(primary: str = "opinion", secondary: Sequence[str] = ()) -> Any:
    def respond(messages: Any, output_model: Any) -> BaseModel:
        return ClassifyTypeOutput(
            primary_type=primary,
            secondary_types=list(secondary),
            confidence=0.9,
            rationale="The abstract argues a position from the title and abstract alone.",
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
    from tests.test_label_substep import label_responder

    base: dict[LlmTask, Any] = {
        LlmTask.CLASSIFY_TYPE: classify_responder(),
        LlmTask.SUMMARIZE: summarize_responder,
        LlmTask.SUMMARIZE_SECTION_NOTES: notes_responder,
        # one label_paper call per paper since 0022: answer with zero labels
        LlmTask.LABEL_PAPER: label_responder(),
    }
    base.update(responders or {})
    return FakeLlmClient(base)


class StaticSettingsReader:
    """A ``SettingsReader`` over a fixed models mapping (mirrors the ``llm.models`` setting)."""

    def __init__(self, models: dict[LlmTask, str]) -> None:
        self._models = models

    async def load(self) -> LlmRuntimeSettings:
        return LlmRuntimeSettings(models=self._models)


async def make_reader(db: AsyncSession) -> SettingsReader:
    """A ``SettingsReader`` over the live ``llm.models`` setting, so the sub-steps and the API's
    currency rule compute the same model."""
    return StaticSettingsReader(dict(await get_llm_models(db)))


async def active_prompts(db: AsyncSession) -> InMemoryPromptRepo:
    """An ``InMemoryPromptRepo`` over the DB's active ``prompt_templates`` rows (the shipped T17
    defaults for tasks without one) — the same versions the API's session-based loaders see."""
    rows = (
        (await db.execute(select(PromptTemplate).where(PromptTemplate.active.is_(True))))
        .scalars()
        .all()
    )
    by_task = {
        row.task: ContractPromptTemplate(
            task=row.task, version=row.version, system=row.system, user=row.user
        )
        for row in rows
    }
    for template in DEFAULT_PROMPT_TEMPLATES:
        by_task.setdefault(template.task, template)
    return InMemoryPromptRepo(list(by_task.values()))


async def build_substep(db: AsyncSession) -> ClassifyTypeSubstep:
    """A ``ClassifyTypeSubstep`` wired like production: prompts and settings reader resolved
    against ``db`` (so the written versions match the API's session-based currency rule)."""
    return ClassifyTypeSubstep(
        prompts=await active_prompts(db), settings_reader=await make_reader(db)
    )


def make_step_ctx(
    db: AsyncSession, paper_id: uuid.UUID, publisher: RecordingPublisher | None = None
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=db,
        enqueue=RecordingEnqueuer(),
        publish=publisher or RecordingPublisher(),
    )


def make_analysis_ctx(
    db: AsyncSession,
    paper_id: uuid.UUID,
    llm: LlmClient,
    publisher: RecordingPublisher | None = None,
) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=db,
        llm=llm,
        publish=(publisher or RecordingPublisher()),
    )


async def make_needs_pdf_paper(
    db: AsyncSession, abstract: str | None = LONG_ABSTRACT, **kwargs: Any
) -> Paper:
    """A paywalled paper: parked as ``needs_pdf`` with an abstract from the sources."""
    paper = Paper(
        title=kwargs.pop("title", "Recurrent neural networks as versatile tools of neuroscience"),
        doi=kwargs.pop("doi", f"10.5555/u2-{uuid.uuid4().hex[:8]}"),
        abstract=abstract,
        status=kwargs.pop("status", PaperStatus.NEEDS_PDF),
        pdf_status=kwargs.pop("pdf_status", PdfStatus.NOT_FOUND),
        in_library=kwargs.pop("in_library", True),
        **kwargs,
    )
    db.add(paper)
    await db.flush()
    return paper


async def seed_parsed(db: AsyncSession, paper: Paper) -> list[PaperSection]:
    """T20's parse outputs (what a PDF upload + parse leaves behind): one ``paper_texts`` row
    plus the body sections."""
    db.add(
        PaperText(
            paper_id=paper.id,
            tei_storage_key="tei/u2/paper.xml",
            parsed_at=datetime.now(UTC),
            grobid_version="0.9.1",
        )
    )
    sections = [
        (SectionKind.ABSTRACT, "Abstract", LONG_ABSTRACT),
        (SectionKind.INTRO, "1 Introduction", "Prior work did Y. We propose X instead."),
        (SectionKind.METHODS, "2 Methods", "X works by ..."),
        (SectionKind.CONCLUSION, "4 Conclusion", "We proposed X and it works."),
    ]
    out: list[PaperSection] = []
    for ordinal, (kind, heading, text) in enumerate(sections):
        section = PaperSection(
            paper_id=paper.id, ordinal=ordinal, kind=kind, heading=heading, text=text
        )
        db.add(section)
        out.append(section)
    await db.flush()
    return out
