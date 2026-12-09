"""Tests for manual label pools (``auto_label = false``, e.g. the seeded "My labels") are never
labelled by the LLM — the ``label`` sub-step (full-text and abstract paths) skips them, and the
currency rule ignores them.

Runs against the rolled-back ``db_session`` with a :class:`FakeLlmClient`; no live network, no
real LLM (same setup as ``test_label_substep.py``).
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus, PdfStatus
from paperz.contracts.fakes import FakeLlmClient, InMemoryPromptRepo, RecordingPublisher
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.llm import DEFAULT_LLM_MODEL
from paperz.labels.candidates import load_active_pools, load_auto_label_pools
from paperz.llm.defaults import ALL_DEFAULT_TEMPLATES, ensure_defaults
from paperz.llm.settings import LlmRuntimeSettings
from paperz.models.analysis import PaperClassification, PaperType, Summary
from paperz.models.labels import Label, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    label_pool_staleness,
)
from paperz.pipeline.steps.analyze.label import LabelSubstep
from paperz.schemas.llm_outputs_labels import (
    ExistingLabelAssignment,
    LabelPaperOutput,
)
from tests.test_abstract_basis_support import LONG_ABSTRACT, make_needs_pdf_paper, seed_parsed

pytestmark = pytest.mark.db

PROMPTS = InMemoryPromptRepo(list(ALL_DEFAULT_TEMPLATES))


class StaticReader:
    async def load(self) -> LlmRuntimeSettings:
        return LlmRuntimeSettings()


READER = StaticReader()


def label_responder(existing: list[tuple[str, float, str]] | None = None) -> Any:
    def respond(messages: Any, output_model: Any) -> LabelPaperOutput:
        return LabelPaperOutput(
            existing_labels=[
                ExistingLabelAssignment(name=name, confidence=confidence, rationale=rationale)
                for name, confidence, rationale in existing or []
            ],
            new_labels=[],
        )

    return respond


async def make_pool(db: AsyncSession, name: str, *, auto_label: bool = True) -> LabelPool:
    pool = LabelPool(name=name, description=f"{name} pool", auto_label=auto_label)
    db.add(pool)
    await db.flush()
    return pool


async def make_label(
    db: AsyncSession,
    pool: LabelPool,
    name: str,
    *,
    created_by: LabelCreatedBy = LabelCreatedBy.USER,
) -> Label:
    label = Label(pool_id=pool.id, name=name, description="d", created_by=created_by)
    db.add(label)
    await db.flush()
    return label


async def make_fulltext_paper(db: AsyncSession, title: str = "A test paper") -> Paper:
    paper = Paper(
        title=title,
        doi=f"10.5555/r3-{uuid.uuid4().hex[:8]}",
        abstract=LONG_ABSTRACT,
        status=PaperStatus.ANALYZING,
        pdf_status=PdfStatus.FOUND,
    )
    db.add(paper)
    await db.flush()
    await seed_parsed(db, paper)
    return paper


async def seed_classification_and_summary(db: AsyncSession, paper: Paper) -> None:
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
            tldr="We propose X and evaluate it.",
            model=DEFAULT_LLM_MODEL,
            prompt_version="summarize@v1",
            paper_type_version=method.version,
        )
    )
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


async def labelling_row(
    db: AsyncSession, paper_id: uuid.UUID, pool_id: uuid.UUID
) -> PaperPoolLabeling | None:
    return (
        await db.execute(
            select(PaperPoolLabeling).where(
                PaperPoolLabeling.paper_id == paper_id, PaperPoolLabeling.pool_id == pool_id
            )
        )
    ).scalar_one_or_none()


async def paper_label_rows(db: AsyncSession, paper_id: uuid.UUID) -> list[PaperLabel]:
    return list(
        (await db.execute(select(PaperLabel).where(PaperLabel.paper_id == paper_id)))
        .scalars()
        .all()
    )


# --- pool loading -----------------------------------------------------------------------------


async def test_load_auto_label_pools_excludes_manual_and_archived(
    db_session: AsyncSession,
) -> None:
    auto = await make_pool(db_session, "Topics", auto_label=True)
    manual = await make_pool(db_session, "My stuff", auto_label=False)
    archived = await make_pool(db_session, "Old", auto_label=True)
    archived.archived_at = datetime.now(UTC)
    await db_session.flush()

    active = await load_active_pools(db_session)
    # Active pools: both test pools plus the seeded "My labels" (migration 0015, manual).
    assert {auto.id, manual.id} <= {p.id for p in active}
    auto_only = await load_auto_label_pools(db_session)
    # Manual, archived and the seeded manual pool are all excluded.
    assert [p.id for p in auto_only] == [auto.id]


# --- the sub-step skips manual pools -----------------------------------------------------------


async def test_substep_skips_manual_pools_no_call_no_row(db_session: AsyncSession) -> None:
    """One auto + one manual pool: exactly one ``label_paper`` call (for the auto pool); the
    manual pool gets no call, no ``paper_pool_labelings`` row and no ``paper_labels`` row, and
    its labels are not sent as candidates in the prompt."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    auto_pool = await make_pool(db_session, "Topics")
    manual_pool = await make_pool(db_session, "My stuff", auto_label=False)
    gnn = await make_label(db_session, auto_pool, "GNNs")
    manual_label = await make_label(db_session, manual_pool, "AI Benchmark")

    llm = FakeLlmClient({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    assert not await substep.is_current(ctx)  # the auto pool has no labelling yet
    await substep.run(ctx)

    assert len(llm.calls) == 1
    # The pool section (name, candidates) is rendered into the prompt across all messages.
    prompt = "\n".join(m["content"] for m in llm.calls[0].messages)
    assert "Topics" in prompt
    assert "My stuff" not in prompt
    assert "AI Benchmark" not in prompt  # manual pool labels are never candidates
    assert "GNNs" in prompt

    assert await labelling_row(db_session, paper.id, auto_pool.id) is not None
    assert await labelling_row(db_session, paper.id, manual_pool.id) is None
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == gnn.id
    assert all(r.label_id != manual_label.id for r in rows)
    assert await substep.is_current(ctx)


async def test_only_manual_pools_is_current_and_makes_no_call(db_session: AsyncSession) -> None:
    """With only a manual pool, the LABEL output is vacuously current and the sub-step makes no
    LLM call at all (the ``pdf_search`` abstract hook behaves the same)."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    manual_pool = await make_pool(db_session, "My stuff", auto_label=False)
    await make_label(db_session, manual_pool, "AI Benchmark")

    llm = FakeLlmClient({LlmTask.LABEL_PAPER: label_responder()})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    assert await substep.is_current(ctx)
    await substep.run(ctx)
    assert llm.calls == [] and llm.embedded == []
    assert await labelling_row(db_session, paper.id, manual_pool.id) is None
    assert await paper_label_rows(db_session, paper.id) == []
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert states[0].current and not states[0].exists


async def test_abstract_path_also_skips_manual_pools(db_session: AsyncSession) -> None:
    """The ``pdf_search`` hook's abstract-basis path: one call for the auto pool only."""
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)
    auto_pool = await make_pool(db_session, "Topics")
    manual_pool = await make_pool(db_session, "My stuff", auto_label=False)
    await make_label(db_session, auto_pool, "GNNs")
    await make_label(db_session, manual_pool, "AI Benchmark")

    llm = FakeLlmClient({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run_from_abstract(ctx)

    assert len(llm.calls) == 1
    prompt = "\n".join(m["content"] for m in llm.calls[0].messages)
    assert "My stuff" not in prompt and "AI Benchmark" not in prompt
    assert "Topics" in prompt
    assert await labelling_row(db_session, paper.id, auto_pool.id) is not None
    assert await labelling_row(db_session, paper.id, manual_pool.id) is None
    assert await substep.is_current(ctx)


# --- currency ignores manual pools -------------------------------------------------------------


async def test_currency_ignores_manual_pools_even_with_stale_rows(db_session: AsyncSession) -> None:
    """A pool switched from auto to manual keeps its old ``paper_pool_labelings`` rows (R3), but
    the currency rule ignores them: even a stale, old-version row does not make the LABEL output
    stale, and ``label_pool_staleness`` does not list the manual pool."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    auto_pool = await make_pool(db_session, "Topics")
    manual_pool = await make_pool(db_session, "My stuff", auto_label=False)

    # The manual pool carries legacy rows from when it was auto-labelled: stale, old versions.
    db_session.add(
        PaperPoolLabeling(
            paper_id=paper.id,
            pool_id=manual_pool.id,
            model="old-model",
            prompt_version="label_paper@v0|basis=full_text",
            pool_version=99,
            stale=True,
        )
    )
    llm = FakeLlmClient({LlmTask.LABEL_PAPER: label_responder()})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())
    await substep.run(ctx)  # labels the auto pool only

    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert states[0].current, states[0].reason
    assert await substep.is_current(ctx)

    staleness = await label_pool_staleness(
        db_session, paper, model=DEFAULT_LLM_MODEL, base_prompt_version="label_paper@v1"
    )
    assert [s.pool.id for s in staleness] == [auto_pool.id]

    # Flipping the auto pool's row stale is still reported (the rule itself is unchanged).
    labelling = await labelling_row(db_session, paper.id, auto_pool.id)
    assert labelling is not None
    labelling.stale = True
    await db_session.flush()
    states = await analysis_output_staleness(
        db_session, paper.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert not states[0].current


async def test_human_labels_of_manual_pool_are_untouched_by_relabelling(
    db_session: AsyncSession,
) -> None:
    """A human label in a manual pool survives a full ``label`` run untouched (no LLM row is
    written next to it, since the pool is skipped)."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await make_pool(db_session, "Topics")
    manual_pool = await make_pool(db_session, "My stuff", auto_label=False)
    benchmark = await make_label(db_session, manual_pool, "AI Benchmark")
    db_session.add(
        PaperLabel(
            paper_id=paper.id,
            label_id=benchmark.id,
            source=PaperLabelSource.HUMAN,
            rejected=False,
        )
    )
    await db_session.flush()

    llm = FakeLlmClient({LlmTask.LABEL_PAPER: label_responder()})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())
    await substep.run(ctx)

    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1
    assert rows[0].label_id == benchmark.id and rows[0].source is PaperLabelSource.HUMAN
    assert rows[0].confidence is None and rows[0].model is None
