"""Tests for the ``label`` analysis sub-step itself — design §6.5c, §4.5; follow-up round
2026-12-14 (one label vocabulary, no pools, one ``label_paper`` call per paper).

All tests run against the rolled-back ``db_session`` with a
:class:`~paperz.contracts.fakes.FakeLlmClient` whose ``embed`` is overridden to return vectors
with **known cosines** (unit vectors ``cos·e0 + sin·e1``), so the dedup thresholds are tested
exactly, not through the hash-based fake embedding. No live network, no real LLM.

Covered: one ``label_paper`` call per paper (also with an empty vocabulary); existing-label
writes (rows, ``paper_labelings``, currency); new-label creation with embedding +
``LabelCreated``; the dedup thresholds (auto-merge, LLM tie-break both ways, below-threshold
create) and the ``labels.dedup`` setting; the global exact-name duplicate check; alias and
``merged_into`` resolution; unknown "existing" names going through dedup; human add/remove
surviving a relabel; the ``labels.labelling`` budget cap; the abstract basis and the abstract →
full-text relabel after a PDF upload + parse; currency agreement between the sub-step and the
API's ``analysis_output_staleness``, including a guidance change; concurrent label creation
(ON CONFLICT reuse); top-K candidate selection for large vocabularies; ``LlmUnavailable``
propagation.
"""

import math
import re
import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    SettingKey,
)
from paperz.contracts.events import LabelCreated
from paperz.contracts.fakes import (
    FakeLlmClient,
    InMemoryPromptRepo,
    RecordingPublisher,
    fake_embedding,
)
from paperz.contracts.labels import (
    DEFAULT_LABELLING_GUIDANCE,
    LabelCreatedBy,
    PaperLabelSource,
)
from paperz.contracts.llm import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_LLM_MODEL,
    EMBEDDING_DIM,
    EmbeddingResult,
    LlmUnavailable,
    LlmUsage,
)
from paperz.labels.dedup import create_label, label_embedding_text
from paperz.labels.settings import save_labelling
from paperz.llm.defaults import ALL_DEFAULT_TEMPLATES, ensure_defaults
from paperz.llm.settings import LlmRuntimeSettings
from paperz.models.analysis import PaperClassification, PaperType, Summary
from paperz.models.labels import Label, LabelAlias, PaperLabel, PaperLabeling
from paperz.models.ops import Setting
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    basis_of_prompt_version,
)
from paperz.pipeline.steps.analyze.label import LabelSubstep
from paperz.schemas.analysis import ClassificationBasis
from paperz.schemas.llm_outputs_labels import (
    ExistingLabelAssignment,
    LabelDedupOutput,
    LabelPaperOutput,
    ProposedNewLabel,
)
from tests.test_abstract_basis_support import LONG_ABSTRACT, make_needs_pdf_paper, seed_parsed

pytestmark = pytest.mark.db

PROMPTS = InMemoryPromptRepo(list(ALL_DEFAULT_TEMPLATES))
PROMPT_VERSION = "label_paper@v2"


class StaticReader:
    """A ``SettingsReader`` with the default models (``mistral-large-4`` / ``mistral-embed``)."""

    async def load(self) -> LlmRuntimeSettings:
        return LlmRuntimeSettings()


READER = StaticReader()


def vec(cosine: float) -> list[float]:
    """A unit vector of length ``EMBEDDING_DIM`` whose cosine to ``vec(1.0)`` is exactly
    ``cosine`` (``cosine·e0 + sqrt(1-cos²)·e1``)."""
    v = [0.0] * EMBEDDING_DIM
    v[0] = cosine
    v[1] = math.sqrt(max(0.0, 1.0 - cosine * cosine))
    return v


class ControlledEmbedLlm(FakeLlmClient):
    """A ``FakeLlmClient`` whose ``embed`` returns registered vectors per text (falling back to
    the deterministic hash embedding), so tests control cosines exactly."""

    def __init__(
        self,
        responders: dict[LlmTask, Any] | None = None,
        vectors: dict[str, list[float]] | None = None,
    ) -> None:
        super().__init__(responders)
        self.vectors = vectors or {}

    async def embed(self, texts: Any, *, paper_id: Any = None) -> EmbeddingResult:
        if self.unavailable > 0:
            self.unavailable -= 1
            raise LlmUnavailable(60.0)
        self.embedded.extend(texts)
        vectors = [self.vectors.get(text) or fake_embedding(text) for text in texts]
        usage = LlmUsage(
            model=DEFAULT_EMBED_MODEL,
            input_tokens=sum(max(1, len(t) // 4) for t in texts),
            output_tokens=0,
            cost_usd=0.0,
        )
        return EmbeddingResult(vectors=vectors, usage=usage)


def label_responder(
    existing: list[tuple[str, float, str]] | None = None,
    new: list[tuple[str, str, str]] | None = None,
) -> Any:
    """A ``label_paper`` responder: ``existing`` = (name, confidence, rationale),
    ``new`` = (name, description, rationale)."""

    def respond(messages: Any, output_model: Any) -> LabelPaperOutput:
        return LabelPaperOutput(
            existing_labels=[
                ExistingLabelAssignment(name=name, confidence=confidence, rationale=rationale)
                for name, confidence, rationale in existing or []
            ],
            new_labels=[
                ProposedNewLabel(name=name, description=description, rationale=rationale)
                for name, description, rationale in new or []
            ],
        )

    return respond


def dedup_responder(same: bool) -> Any:
    def respond(messages: Any, output_model: Any) -> LabelDedupOutput:
        return LabelDedupOutput(
            same=same, rationale="Same concept." if same else "Different topics."
        )

    return respond


async def make_label(
    db: AsyncSession,
    name: str,
    description: str = "",
    *,
    embedding: list[float] | None = None,
    merged_into: Any = None,
    created_by: LabelCreatedBy = LabelCreatedBy.USER,
) -> Label:
    label = Label(
        name=name,
        description=description,
        embedding=embedding,
        embedding_model=DEFAULT_EMBED_MODEL if embedding is not None else None,
        merged_into=merged_into,
        created_by=created_by,
    )
    db.add(label)
    await db.flush()
    return label


async def make_fulltext_paper(db: AsyncSession, title: str = "A test paper") -> Paper:
    paper = Paper(
        title=title,
        doi=f"10.5555/t32-{uuid.uuid4().hex[:8]}",
        abstract=LONG_ABSTRACT,
        status=PaperStatus.ANALYZING,
        pdf_status=PdfStatus.FOUND,
        in_library=True,  # only library papers are labelled (L2)
    )
    db.add(paper)
    await db.flush()
    await seed_parsed(db, paper)
    return paper


async def seed_classification_and_summary(
    db: AsyncSession, paper: Paper, tldr: str = "We propose X and evaluate it."
) -> None:
    method = (
        await db.execute(
            select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
        )
    ).scalar_one()
    db.add(
        PaperClassification(
            paper_id=paper.id,
            source=ClassificationSource.LLM,
            primary_type_id=method.id,
            secondary_type_ids=[],
            confidence=0.9,
            rationale="The abstract proposes a method.",
            model=DEFAULT_LLM_MODEL,
            prompt_version="classify_type@v2",
            paper_type_version=method.version,
        )
    )
    db.add(
        Summary(
            paper_id=paper.id,
            version=1,
            primary_type_id=method.id,
            content={"contributions": ["X"]},
            tldr=tldr,
            model=DEFAULT_LLM_MODEL,
            prompt_version="summarize@v1",
            paper_type_version=method.version,
        )
    )
    await db.flush()


async def set_setting(db: AsyncSession, key: SettingKey, value: Any) -> None:
    """Upsert a runtime settings row (the migrations seed them, so insert-or-update)."""
    row = await db.get(Setting, key)
    if row is None:
        db.add(Setting(key=key, value=value))
    else:
        row.value = value
    await db.flush()


def make_analysis_ctx(
    db: AsyncSession, paper_id: uuid.UUID, llm: FakeLlmClient, publisher: RecordingPublisher
) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=db,
        llm=llm,
        publish=publisher,
    )


def make_substep() -> LabelSubstep:
    return LabelSubstep(prompts=PROMPTS, settings_reader=READER)


async def paper_label_rows(db: AsyncSession, paper_id: uuid.UUID) -> list[PaperLabel]:
    return list(
        (await db.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
        .scalars()
        .all()
    )


async def all_labels(db: AsyncSession) -> list[Label]:
    return list((await db.execute(select(Label).order_by(Label.name, Label.id))).scalars().all())


async def labelling_row(db: AsyncSession, paper_id: uuid.UUID) -> PaperLabeling | None:
    return (
        await db.execute(select(PaperLabeling).where(PaperLabeling.paper_id == paper_id))
    ).scalar_one_or_none()


def candidate_names(call: Any) -> list[str]:
    """The candidate label names as rendered in the ``label_paper`` v2 system prompt."""
    system_msg = call.messages[0]["content"]
    return re.findall(r"^### (.+)$", system_msg, flags=re.MULTILINE)


# --- one call per paper --------------------------------------------------------------------------


async def test_one_call_per_paper_and_none_before_the_first_run(db_session: AsyncSession) -> None:
    """A paper with no labelling row is not current; the sub-step makes exactly one
    ``label_paper`` call — even with an empty vocabulary (every label is a candidate, but there
    are none yet)."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder()})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    assert not await substep.is_current(ctx)
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert not states[0].current and not states[0].exists
    assert states[0].reason == "never labelled"

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    call = llm.calls[0]
    assert call.paper_id == paper.id
    assert call.prompt_version == PROMPT_VERSION
    # The prompt carried the guidance, the paper and the summary of the same run; with an empty
    # vocabulary the prompt says so.
    system_msg = call.messages[0]["content"]
    user_msg = call.messages[-1]["content"]
    assert DEFAULT_LABELLING_GUIDANCE in system_msg
    assert "no labels in the vocabulary yet" in system_msg
    assert paper.title is not None and paper.title in user_msg
    assert "We propose X and evaluate it." in user_msg
    assert "X" in user_msg  # contributions
    # The run is current afterwards (even though it produced zero labels).
    assert await substep.is_current(ctx)
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert states[0].current and states[0].exists
    # A second run makes no call.
    await substep.run(ctx)
    assert len(llm.calls) == 1


async def test_existing_labels_are_written_with_labelling_record(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper, tldr="We propose X and evaluate it.")
    gnn = await make_label(db_session, "Graph Neural Networks", "GNNs", embedding=vec(1.0))
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(
                existing=[("Graph Neural Networks", 0.9, "The paper is about GNNs.")]
            )
        }
    )
    publisher = RecordingPublisher()
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, publisher)
    assert not await substep.is_current(ctx)

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    call = llm.calls[0]
    assert call.prompt_version == PROMPT_VERSION
    system_msg = call.messages[0]["content"]
    assert "Graph Neural Networks" in system_msg  # the candidate
    # The llm row: confidence / rationale / model / prompt version.
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.label_id == gnn.id
    assert row.source is PaperLabelSource.LLM
    assert row.rejected is False
    assert row.confidence == 0.9
    assert row.rationale == "The paper is about GNNs."
    assert row.model == DEFAULT_LLM_MODEL
    assert row.prompt_version == PROMPT_VERSION
    # The paper_labelings record (current even though only one label was assigned).
    labelling = await labelling_row(db_session, paper.id)
    assert labelling is not None
    assert labelling.model == DEFAULT_LLM_MODEL
    assert labelling.prompt_version == PROMPT_VERSION
    assert labelling.labelling_version == 1
    assert labelling.stale is False
    # No label was created; after the run the sub-step is current.
    assert await all_labels(db_session) == [gnn]
    assert not [e for e in publisher.events if isinstance(e, LabelCreated)]
    assert await substep.is_current(ctx)


# --- new-label creation and dedup --------------------------------------------------------------


async def test_new_label_is_created_with_embedding_and_event(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    proposal = (
        "Diffusion Models",
        "Generative models based on diffusion processes.",
        "No label fits.",
    )
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(1.0)}
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(new=[proposal])}, vectors=vectors
    )
    publisher = RecordingPublisher()
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, publisher)

    await substep.run(ctx)

    labels = await all_labels(db_session)
    assert len(labels) == 1
    created = labels[0]
    assert created.name == "Diffusion Models"
    assert created.description == proposal[1]
    assert created.created_by is LabelCreatedBy.LLM
    assert created.created_from_paper_id == paper.id
    assert created.embedding == pytest.approx(vec(1.0))
    assert created.embedding_model == DEFAULT_EMBED_MODEL
    events = [e for e in publisher.events if isinstance(e, LabelCreated)]
    assert len(events) == 1
    assert events[0].label_id == created.id
    assert events[0].name == "Diffusion Models"
    assert events[0].created_by is LabelCreatedBy.LLM
    assert not hasattr(events[0], "pool_id")
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == created.id
    assert rows[0].confidence is None  # proposed new labels carry no confidence
    assert rows[0].rationale == "No label fits."


async def test_dedup_auto_merge_above_threshold(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    existing = await make_label(db_session, "Diffusion Models", "d", embedding=vec(1.0))
    proposal = ("Diffusion Models For Images", "Image diffusion.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.95)}  # >= auto_merge 0.92
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(new=[proposal]),
            LlmTask.LABEL_DEDUP: dedup_responder(True),
        },
        vectors=vectors,
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]  # no label_dedup call
    labels = await all_labels(db_session)
    assert labels == [existing]  # mapped to the existing label, nothing created
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == existing.id


async def test_dedup_llm_tie_break_same_maps_to_existing(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    existing = await make_label(db_session, "Diffusion Models", "d", embedding=vec(1.0))
    # Five papers carry the existing label -> example titles for the dedup prompt (capped at 3).
    for i in range(5):
        other = Paper(title=f"Carrying paper {i}", doi=f"10.5555/t32-carry-{i}", in_library=True)
        db_session.add(other)
        await db_session.flush()
        db_session.add(
            PaperLabel(
                paper_id=other.id,
                label_id=existing.id,
                source=PaperLabelSource.LLM,
                rejected=False,
            )
        )
    await db_session.flush()
    proposal = ("Diffusion For Images", "Image generation with diffusion.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.85)}  # between 0.80 and 0.92
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(new=[proposal]),
            LlmTask.LABEL_DEDUP: dedup_responder(True),
        },
        vectors=vectors,
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER, LlmTask.LABEL_DEDUP]
    dedup_call = llm.calls[1]
    assert dedup_call.paper_id == paper.id
    dedup_user = dedup_call.messages[-1]["content"]
    assert "Diffusion For Images" in dedup_user and "Diffusion Models" in dedup_user
    # At most DEDUP_MAX_EXAMPLE_TITLES example titles of the existing label are sent.
    example_lines = [
        line for line in dedup_user.splitlines() if line.strip().startswith("- Carrying")
    ]
    assert len(example_lines) == 3
    assert await all_labels(db_session) == [existing]
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == existing.id


async def test_dedup_llm_tie_break_different_creates(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    existing = await make_label(db_session, "Diffusion Models", "d", embedding=vec(1.0))
    proposal = ("Image Generation", "Generating images.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.85)}
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(new=[proposal]),
            LlmTask.LABEL_DEDUP: dedup_responder(False),
        },
        vectors=vectors,
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER, LlmTask.LABEL_DEDUP]
    labels = await all_labels(db_session)
    assert len(labels) == 2
    created = next(label for label in labels if label.id != existing.id)
    assert created.name == "Image Generation"
    assert created.created_by is LabelCreatedBy.LLM
    assert created.embedding == pytest.approx(vec(0.85))


async def test_dedup_below_threshold_creates_without_llm_call(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_label(db_session, "Diffusion Models", "d", embedding=vec(1.0))
    proposal = ("Quantum Error Correction", "QEC codes.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.5)}  # < ask_llm 0.80
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(new=[proposal])}, vectors=vectors
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER]
    assert len(await all_labels(db_session)) == 2


async def test_dedup_thresholds_come_from_the_settings_row(db_session: AsyncSession) -> None:
    """``labels.dedup`` overrides the shipped thresholds: with auto_merge 0.99 / ask_llm 0.90 a
    cosine of 0.95 no longer auto-merges but asks the LLM."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    existing = await make_label(db_session, "Diffusion Models", "d", embedding=vec(1.0))
    await set_setting(db_session, SettingKey.LABELS_DEDUP, {"auto_merge": 0.99, "ask_llm": 0.90})
    proposal = ("Diffusion Models For Images", "Image diffusion.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.95)}
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(new=[proposal]),
            LlmTask.LABEL_DEDUP: dedup_responder(False),
        },
        vectors=vectors,
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert [call.task for call in llm.calls] == [LlmTask.LABEL_PAPER, LlmTask.LABEL_DEDUP]
    labels = await all_labels(db_session)
    assert len(labels) == 2  # dedup said "different" -> created
    assert existing.id in {label.id for label in labels}


async def test_exact_name_created_earlier_blocks_a_second_creation(
    db_session: AsyncSession,
) -> None:
    """The global duplicate check: a label created by an earlier run (any source) blocks a second
    creation of the same name — exact match short-circuits before any embedding."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    existing = await make_label(db_session, "Graph ML", "d", embedding=vec(0.0))
    # Same name, different case and whitespace: exact match, no embedding, no creation.
    proposal = ("graph   ML", "Whatever.", "r")
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(new=[proposal])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert await all_labels(db_session) == [existing]
    assert label_embedding_text(proposal[0], proposal[1]) not in llm.embedded
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == existing.id


# --- name resolution ---------------------------------------------------------------------------


async def test_alias_and_merged_label_names_resolve_to_the_survivor(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    survivor = await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    merged = await make_label(
        db_session, "Old GNN Label", "d", embedding=vec(0.5), merged_into=survivor.id
    )
    db_session.add(LabelAlias(label_id=survivor.id, alias="Graph Neural Networks"))
    db_session.add(LabelAlias(label_id=merged.id, alias="legacy gnn"))
    await db_session.flush()
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(
                existing=[
                    ("graph neural networks", 0.8, "via the alias"),  # alias, case-insensitive
                    ("LEGACY GNN", 0.7, "via the merged label's alias"),
                ]
            )
        }
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    # Both names resolved to the survivor: one llm row (deduplicated by label).
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1
    assert rows[0].label_id == survivor.id
    assert rows[0].confidence == 0.8  # the higher-confidence assignment wins
    assert len(await all_labels(db_session)) == 2  # merged label kept, nothing created


async def test_unknown_existing_name_is_treated_as_a_proposed_new_label(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    # "Quantum Stuff" is not a candidate name: it must go through dedup (and be created), never
    # dropped silently.
    vectors = {label_embedding_text("Quantum Stuff", "The paper is about quantum stuff."): vec(0.0)}
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(
                existing=[("Quantum Stuff", 0.8, "The paper is about quantum stuff.")]
            )
        },
        vectors=vectors,
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    labels = await all_labels(db_session)
    assert len(labels) == 2
    created = next(label for label in labels if label.name == "Quantum Stuff")
    assert created.created_by is LabelCreatedBy.LLM
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == created.id


# --- human overrides and the budget cap ----------------------------------------------------------


async def test_human_add_and_remove_survive_a_relabel(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    label_a = await make_label(db_session, "A", "d")
    label_b = await make_label(db_session, "B", "d")
    label_c = await make_label(db_session, "C", "d")
    human_row = PaperLabel(
        paper_id=paper.id, label_id=label_a.id, source=PaperLabelSource.HUMAN, rejected=False
    )
    rejected_row = PaperLabel(
        paper_id=paper.id, label_id=label_b.id, source=PaperLabelSource.HUMAN, rejected=True
    )
    old_llm_row = PaperLabel(
        paper_id=paper.id,
        label_id=label_c.id,
        source=PaperLabelSource.LLM,
        rejected=False,
        confidence=0.4,
        rationale="old",
        model=DEFAULT_LLM_MODEL,
        prompt_version=PROMPT_VERSION,
    )
    db_session.add_all([human_row, rejected_row, old_llm_row])
    await db_session.flush()
    # The relabel returns A (also human-added) and B (human-rejected), but not C.
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(existing=[("A", 0.9, "r"), ("B", 0.9, "r")])}
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    rows = await paper_label_rows(db_session, paper.id)
    by_label_source = {(row.label_id, row.source): row for row in rows}
    # Human add survives untouched (same row id).
    assert by_label_source[(label_a.id, PaperLabelSource.HUMAN)].id == human_row.id
    # The LLM may still write its own row next to the human one.
    assert (label_a.id, PaperLabelSource.LLM) in by_label_source
    # Human removal: the rejected row survives and no llm row is written for B.
    assert by_label_source[(label_b.id, PaperLabelSource.HUMAN)].id == rejected_row.id
    assert (label_b.id, PaperLabelSource.LLM) not in by_label_source
    # C was not returned: its llm row is deleted.
    assert label_c.id not in {row.label_id for row in rows}


async def test_max_labels_per_paper_caps_by_confidence(db_session: AsyncSession) -> None:
    """The budget comes from ``labels.labelling.max_labels_per_paper`` (default 10): with 2, the
    two highest-confidence assignments are kept."""
    await ensure_defaults(db_session)
    await set_setting(
        db_session,
        SettingKey.LABELS_LABELLING,
        {"guidance": DEFAULT_LABELLING_GUIDANCE, "max_labels_per_paper": 2, "version": 1},
    )
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    labels = {name: await make_label(db_session, name, "d") for name in ("L1", "L2", "L3")}
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(
                existing=[("L1", 0.5, "r"), ("L2", 0.9, "r"), ("L3", 0.7, "r")]
            )
        }
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    # The prompt carries the budget.
    system_msg = llm.calls[0].messages[0]["content"]
    assert "at most 2 labels" in system_msg
    rows = await paper_label_rows(db_session, paper.id)
    assert {row.label_id for row in rows} == {labels["L2"].id, labels["L3"].id}
    assert {row.confidence for row in rows} == {0.9, 0.7}


# --- abstract basis and relabel after PDF upload --------------------------------------------------


async def test_abstract_basis_then_full_text_relabel_after_pdf_upload(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)  # parked: no text, no PDF
    gnn = await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    publisher = RecordingPublisher()
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, publisher)

    await substep.run_from_abstract(ctx)

    call = llm.calls[0]
    assert call.prompt_version is not None and call.prompt_version.endswith("|basis=abstract")
    labelling = await labelling_row(db_session, paper.id)
    assert labelling is not None
    assert basis_of_prompt_version(labelling.prompt_version) is ClassificationBasis.ABSTRACT
    # Abstract basis is current while the paper has no text and no PDF.
    assert await substep.is_current(ctx)
    # The abstract-basis prompt sends title + abstract only (no tldr/contributions).
    user_msg = call.messages[-1]["content"]
    assert paper.title is not None and paper.title in user_msg
    assert "versatile tools" in user_msg
    assert "tldr" not in user_msg

    # PDF upload + parse: the paper now has text and a PDF.
    paper.pdf_status = PdfStatus.UPLOADED
    paper.status = PaperStatus.ANALYZING
    await seed_parsed(db_session, paper)
    await seed_classification_and_summary(db_session, paper)
    await db_session.flush()

    # The abstract-basis labelling is now out of date, with the reason naming it.
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert not states[0].current
    assert states[0].reason is not None and "labelled from abstract" in states[0].reason
    assert not await substep.is_current(ctx)

    llm2 = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.95, "full text r")])}
    )
    ctx2 = make_analysis_ctx(db_session, paper.id, llm2, RecordingPublisher())
    await substep.run(ctx2)

    call2 = llm2.calls[0]
    assert call2.prompt_version == PROMPT_VERSION  # full-text basis: no basis part
    labelling = await labelling_row(db_session, paper.id)
    assert labelling is not None and labelling.prompt_version == PROMPT_VERSION
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == gnn.id and rows[0].confidence == 0.95
    assert await substep.is_current(ctx2)


# --- currency agreement (API vs sub-step) and a guidance change ---------------------------------


async def test_currency_agrees_between_substep_and_api(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_label(db_session, "GNNs", "d")
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())
    await substep.run(ctx)

    # API side (session-based prompt version + llm.models setting) and sub-step agree: current.
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert states[0].current and states[0].exists and states[0].reason is None
    assert await substep.is_current(ctx)

    # Marking the labelling stale is reported too.
    labelling = await labelling_row(db_session, paper.id)
    assert labelling is not None
    labelling.stale = True
    await db_session.flush()
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert not states[0].current
    assert states[0].reason is not None and "marked stale" in states[0].reason
    assert not await substep.is_current(ctx)

    # A new label appearing in the vocabulary does NOT make the labelling stale.
    labelling.stale = False
    await make_label(db_session, "New Label", "d")
    await db_session.flush()
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert states[0].current


async def test_guidance_change_bumps_the_version_and_stales_the_labelling(
    db_session: AsyncSession,
) -> None:
    """Editing the ``labels.labelling`` guidance bumps its version and marks every labelling
    stale: both the API's LABEL entry and the sub-step's ``is_current`` report it."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_label(db_session, "GNNs", "d")
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())
    await substep.run(ctx)
    assert await substep.is_current(ctx)

    settings = await save_labelling(db_session, guidance="Only method labels, please.")
    assert settings.version == 2

    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert not states[0].current
    assert states[0].reason is not None and "labelling v1 → v2" in states[0].reason
    assert not await substep.is_current(ctx)

    # A no-op save does not bump the version.
    settings = await save_labelling(db_session, guidance="Only method labels, please.")
    assert settings.version == 2

    # Relabelling under the new version makes it current again.
    llm2 = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    ctx2 = make_analysis_ctx(db_session, paper.id, llm2, RecordingPublisher())
    await substep.run(ctx2)
    system_msg = llm2.calls[0].messages[0]["content"]
    assert "Only method labels, please." in system_msg
    assert await substep.is_current(ctx2)
    labelling = await labelling_row(db_session, paper.id)
    assert labelling is not None and labelling.labelling_version == 2 and labelling.stale is False


# --- concurrent creation ------------------------------------------------------------------------


async def test_concurrent_label_creation_reuses_the_row_via_on_conflict(
    db_session: AsyncSession,
) -> None:
    """Two workers proposing the same name: the insert carries ON CONFLICT DO NOTHING on the
    partial unique index and re-selects, so the loser reuses the winner's row instead of failing.

    Simulated in one transaction: the name index was built while the vocabulary was empty, then
    another "worker" inserted the label, and the proposal (not an exact match against the stale
    index) reaches :func:`create_label`, whose insert conflicts."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    # The "other worker's" row, inserted after our (empty) name index was built:
    winner = await make_label(db_session, "Diffusion Models", "winner", embedding=vec(1.0))
    proposal = ("Diffusion Models", "loser description", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.0)}
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(new=[proposal])}, vectors=vectors
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    labels = await all_labels(db_session)
    assert labels == [winner]  # the conflicting insert was a no-op; the row was re-selected
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == winner.id


async def test_create_label_inserts_once_and_reuses_on_conflict(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    first, created = await create_label(
        db_session,
        name="Graph ML",
        description="d",
        embedding=vec(1.0),
        embedding_model=DEFAULT_EMBED_MODEL,
        created_from_paper_id=paper.id,
    )
    assert created is True
    assert first.name == "Graph ML" and first.created_by is LabelCreatedBy.LLM

    second, created2 = await create_label(
        db_session,
        name="graph ml",  # same lower(name): conflicts on the partial unique index
        description="other",
        embedding=vec(0.0),
        embedding_model=DEFAULT_EMBED_MODEL,
        created_from_paper_id=None,
    )
    assert created2 is False
    assert second.id == first.id
    assert second.description == "d"  # the winner's row is untouched
    assert len(await all_labels(db_session)) == 1


# --- top-K candidates for large vocabularies ------------------------------------------------------


async def test_large_vocabulary_sends_top_k_by_similarity_plus_text_matches_plus_most_used(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session, title="Graph Neural Networks for Molecules")
    await seed_classification_and_summary(db_session, paper, tldr="We study graph neural networks.")
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 3)
    # Five labels with embeddings at known cosines to the paper embedding vec(1.0).
    names = ["L099", "L090", "L080", "L070", "L010"]
    cosines = [0.99, 0.90, 0.80, 0.70, 0.10]
    labels = {
        name: await make_label(db_session, name, "d", embedding=vec(cosine))
        for name, cosine in zip(names, cosines, strict=True)
    }
    # A text match: "Graph Neural Networks" occurs as whole words in the title and tldr.
    text_label = await make_label(db_session, "Graph Neural Networks", "d", embedding=vec(0.0))
    # The two least similar labels are the most used (non-rejected rows on library papers).
    for i in range(3):
        other = Paper(title=f"Using paper {i}", doi=f"10.5555/t32-use-{i}", in_library=True)
        db_session.add(other)
        await db_session.flush()
        db_session.add(
            PaperLabel(paper_id=other.id, label_id=labels["L010"].id, source=PaperLabelSource.LLM)
        )
    other = Paper(title="One more", doi="10.5555/t32-use-x", in_library=True)
    db_session.add(other)
    await db_session.flush()
    db_session.add(
        PaperLabel(paper_id=other.id, label_id=labels["L070"].id, source=PaperLabelSource.LLM)
    )
    # The paper embedding exists and was produced by the current model: no embed call needed.
    paper.embedding = vec(1.0)
    paper.embedding_model = DEFAULT_EMBED_MODEL
    await db_session.flush()
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("L099", 0.9, "r")])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert llm.embedded == []  # the paper embedding was reused, not recomputed
    candidates = candidate_names(llm.calls[0])
    # Top-3 by similarity (L099, L090, L080), then the whole-word text match
    # (Molecule Property Prediction), then the most used not already selected (L010, L070).
    assert candidates == ["L099", "L090", "L080", "Graph Neural Networks", "L010", "L070"]
    assert text_label.id in {label.id for label in await all_labels(db_session)}


async def test_large_vocabulary_embeds_title_abstract_when_paper_has_no_embedding(
    db_session: AsyncSession,
) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 2)
    await make_label(db_session, "L099", "d", embedding=vec(0.99))
    await make_label(db_session, "L050", "d", embedding=vec(0.50))
    await make_label(db_session, "L010", "d", embedding=vec(0.10))
    assert paper.embedding is None
    paper_embedding_text = f"{paper.title}\n\n{LONG_ABSTRACT}"
    vectors = {paper_embedding_text: vec(1.0)}
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(existing=[("L099", 0.9, "r")])}, vectors=vectors
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    # The paper embedding fell back to embedding title + abstract.
    assert llm.embedded == [paper_embedding_text]
    candidates = candidate_names(llm.calls[0])
    assert candidates == ["L099", "L050"]  # top-2 by similarity; no usage rows, no extras


async def test_label_embeddings_are_recomputed_when_model_or_null(
    db_session: AsyncSession,
) -> None:
    """A label whose embedding is NULL or from another model is lazily re-embedded (the labels
    service nulls it on create/rename/describe)."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 1)
    stale_label = await make_label(db_session, "Stale", "d", embedding=None)
    other_model = await make_label(db_session, "OtherModel", "d", embedding=vec(1.0))
    other_model.embedding_model = "mistral/other-embed"
    paper.embedding = vec(1.0)
    paper.embedding_model = DEFAULT_EMBED_MODEL
    await db_session.flush()
    texts = {
        label_embedding_text("Stale", "d"): vec(0.99),
        label_embedding_text("OtherModel", "d"): vec(0.10),
    }
    llm = ControlledEmbedLlm(
        {LlmTask.LABEL_PAPER: label_responder(existing=[("Stale", 0.9, "r")])}, vectors=texts
    )
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    assert set(llm.embedded) == set(texts)
    await db_session.refresh(stale_label)
    await db_session.refresh(other_model)
    assert stale_label.embedding == pytest.approx(vec(0.99))
    assert stale_label.embedding_model == DEFAULT_EMBED_MODEL
    assert other_model.embedding == pytest.approx(vec(0.10))
    candidates = candidate_names(llm.calls[0])
    assert candidates == ["Stale"]  # top-1 by similarity after the re-embed


# --- LLM unavailability ---------------------------------------------------------------------------


async def test_llm_unavailable_propagates_from_the_substep(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder()})
    llm.unavailable = 1
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    with pytest.raises(LlmUnavailable):
        await substep.run(ctx)
