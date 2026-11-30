"""Tests for the ``classify_citations`` analysis sub-step (planning T21b;
``paperz.pipeline.steps.analyze.classify_citations``).

All tests use ``FakeLlmClient`` (never a real provider) and the ``db_session`` fixture (a
transaction rolled back after each test). The T17 seed rows (active ``citation_types`` /
``prompt_templates`` v1, ``llm.models`` from migration 0007/0008) are ensured per test with
:func:`paperz.llm.defaults.ensure_defaults`.
"""

import json
import math
import uuid
from collections.abc import Sequence
from typing import Any, cast

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, LlmTask, SettingKey
from paperz.contracts.fakes import FakeLlmClient, LlmResponder, RecordingPublisher
from paperz.contracts.llm import (
    DEFAULT_LLM_MODEL,
    LlmClient,
    LlmMessage,
    LlmResult,
    LlmUnavailable,
    LlmUsage,
)
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
)
from paperz.models.ops import Setting
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.analyze.classify_citations import (
    DEFAULT_BACKGROUND_CONFIDENCE,
    EDGES_PER_CALL,
    FALLBACK_RATIONALE,
    NO_CONTEXT_RATIONALE,
    RETRY_EDGES_PER_CALL,
    ClassifyCitationsSubstep,
    _normalize_contexts,
)
from paperz.schemas.llm_outputs import (
    CitationEdgeClassification,
    ClassifyCitationsOutput,
)


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def make_paper(session: AsyncSession, title: str = "Paper B", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


def make_context(sentence: str, kind: str = "methods", page: int | None = 3) -> dict[str, Any]:
    return {"sentence": sentence, "section_kind": kind, "page": page, "source": "grobid"}


async def make_citation(
    session: AsyncSession,
    citing: Paper,
    *,
    cited: Paper | None = None,
    contexts: Any = None,
    raw_reference: str | None = None,
) -> Citation:
    """One outgoing edge. ``cited`` defaults to a freshly created paper (the
    ``uq_citations_citing_cited`` constraint allows at most one edge per pair), unless
    ``raw_reference`` is given (then the edge stays unresolved, ``cited_id = NULL``)."""
    if cited is None and raw_reference is None:
        cited = await make_paper(session, title=f"Cited {uuid.uuid4().hex[:8]}")
    citation = Citation(
        citing_id=citing.id,
        cited_id=cited.id if cited is not None else None,
        contexts=contexts if contexts is not None else {},
        raw_reference=raw_reference,
        sources=["s2"],
    )
    session.add(citation)
    await session.flush()
    return citation


class _NonValidatingLlmClient:
    """A ``LlmClient`` stand-in that returns the responder's output WITHOUT validating it
    against the output model (simulating a provider that ignores the response schema), so the
    sub-step's server-side backstop is what gets exercised."""

    def __init__(self, responders: dict[LlmTask, Any]) -> None:
        self._responders = responders

    async def complete_structured(
        self,
        *,
        task: LlmTask,
        messages: Sequence[LlmMessage],
        output_model: type[BaseModel],
        prompt_version: str,
        paper_id: Any = None,
        label_id: Any = None,
    ) -> LlmResult[Any]:
        responder = self._responders[task]
        raw = responder(messages, output_model) if callable(responder) else responder
        return LlmResult(
            output=raw,
            usage=LlmUsage(model=DEFAULT_LLM_MODEL, input_tokens=1, output_tokens=1, cost_usd=0.0),
        )

    async def embed(self, texts: Sequence[str], *, paper_id: Any = None) -> Any:
        raise NotImplementedError


def make_ctx(session: AsyncSession, paper_id: uuid.UUID, llm: LlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


def echo_ids(messages: Sequence[LlmMessage]) -> list[str]:
    """The edge ids of the batch, as appended to the user message by the sub-step."""
    content = messages[-1]["content"]
    assert "Edge ids: " in content
    ids: list[str] = json.loads(content.split("Edge ids: ", 1)[1].strip())
    return ids


def citations_responder(
    *,
    types: Sequence[str] = ("uses_method",),
    confidence: float = 0.9,
    omit_first_call: set[str] | None = None,
    extra_unknown: bool = False,
) -> LlmResponder:
    """A ``FakeLlmClient`` responder that echoes every edge id of the batch (like the E2E mock
    LLM), optionally omitting ``omit_first_call`` ids on the first call only (to exercise the
    retry) and optionally adding an unknown echoed id."""
    state = {"calls": 0}

    def respond(messages: Sequence[LlmMessage], output_model: type[BaseModel]) -> BaseModel:
        state["calls"] += 1
        ids = echo_ids(messages)
        omit = omit_first_call if (omit_first_call is not None and state["calls"] == 1) else set()
        edges = [
            CitationEdgeClassification(
                edge_id=edge_id,
                types=list(types),
                confidence=confidence,
                rationale=f"rationale for {edge_id}",
            )
            for edge_id in ids
            if edge_id not in omit
        ]
        if extra_unknown:
            edges.append(
                CitationEdgeClassification(
                    edge_id="not-a-real-edge-id",
                    types=list(types),
                    confidence=confidence,
                    rationale="unknown echo",
                )
            )
        return ClassifyCitationsOutput(edges=edges)

    return respond


async def llm_rows(
    session: AsyncSession, citation_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[CitationClassification]]:
    rows = (
        (
            await session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id.in_(citation_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    out: dict[uuid.UUID, list[CitationClassification]] = {}
    for row in rows:
        out.setdefault(row.citation_id, []).append(row)
    return out


async def type_keys(
    session: AsyncSession, rows: list[CitationClassification]
) -> dict[uuid.UUID, str]:
    """Map each classification row id to its ``citation_types.key``."""
    type_rows = (await session.execute(select(CitationType))).scalars().all()
    key_by_id = {t.id: t.key for t in type_rows}
    return {row.id: key_by_id[row.citation_type_id] for row in rows}


def call_count(llm: FakeLlmClient, task: LlmTask) -> int:
    return sum(1 for call in llm.calls if call.task is task)


# --- unit tests for the context normalization ----------------------------------------------


def test_normalize_contexts_list_shape() -> None:
    raw = [
        {
            "sentence": "We use the dataset of A.",
            "section_kind": "methods",
            "page": 4,
            "source": "grobid",
        },
        {"sentence": "Plain S2 context.", "section_kind": None, "page": None, "source": "s2"},
        "bare string context",
        {"no_sentence": True},
    ]
    contexts, intent = _normalize_contexts(raw)
    assert contexts == [
        {"sentence": "We use the dataset of A.", "section_kind": "methods", "page": 4},
        {"sentence": "Plain S2 context.", "section_kind": "other", "page": None},
        {"sentence": "bare string context", "section_kind": "other", "page": None},
    ]
    assert intent is None


def test_normalize_contexts_dict_shape_with_intents() -> None:
    raw = {"s2": {"contexts": ["We train on A's corpus."], "intents": ["uses-data", "uses-data"]}}
    contexts, intent = _normalize_contexts(raw)
    assert contexts == [
        {"sentence": "We train on A's corpus.", "section_kind": "other", "page": None}
    ]
    assert intent == "uses-data"


def test_normalize_contexts_empty_default() -> None:
    assert _normalize_contexts({}) == ([], None)
    assert _normalize_contexts(None) == ([], None)


# --- sub-step tests --------------------------------------------------------------------------


@pytest.mark.db
async def test_no_outgoing_citations_is_current_and_makes_no_calls(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    assert await substep.is_current(ctx) is True
    await substep.run(ctx)
    assert llm.calls == []


@pytest.mark.db
@pytest.mark.parametrize("n", [1, 20, 21, 45])
async def test_batching_boundaries(db_session: AsyncSession, n: int) -> None:
    """n context edges -> ceil(n / EDGES_PER_CALL) calls, each batch at most EDGES_PER_CALL."""
    paper = await make_paper(db_session, abstract="Abstract of B.")
    ids = []
    for i in range(n):
        citation = await make_citation(
            db_session,
            paper,
            contexts=[make_context(f"B cites A for method {i}.")],
        )
        ids.append(citation.id)
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    assert await substep.is_current(ctx) is False
    await substep.run(ctx)

    calls = [c for c in llm.calls if c.task is LlmTask.CLASSIFY_CITATIONS]
    assert len(calls) == math.ceil(n / EDGES_PER_CALL)
    for call in calls:
        batch_ids = echo_ids(call.messages)
        assert 1 <= len(batch_ids) <= EDGES_PER_CALL
        assert len(set(batch_ids)) == len(batch_ids)
    assert sum(len(echo_ids(c.messages)) for c in calls) == n

    rows_by_edge = await llm_rows(db_session, ids)
    keys = await type_keys(db_session, [r for rows in rows_by_edge.values() for r in rows])
    assert set(rows_by_edge) == set(ids)
    for edge_id in ids:
        rows = rows_by_edge[edge_id]
        assert len(rows) == 1
        row = rows[0]
        assert row.source is ClassificationSource.LLM
        assert keys[row.id] == "uses_method"
        assert row.confidence == 0.9
        assert row.model == DEFAULT_LLM_MODEL
        assert row.prompt_version == calls[0].prompt_version
        assert row.citation_type_version == 1
        assert row.stale is False
    # currency after a successful run
    assert await substep.is_current(ctx) is True


@pytest.mark.db
async def test_edges_without_contexts_get_background_without_llm_call(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    with_ctx = await make_citation(
        db_session, paper, contexts=[make_context("We apply A's method.")]
    )
    without_ctx = await make_citation(db_session, paper, contexts={})
    raw_only = await make_citation(
        db_session, paper, cited=None, contexts=[], raw_reference="Doe et al. 2020"
    )
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)

    # only the edge with contexts reached the LLM
    assert call_count(llm, LlmTask.CLASSIFY_CITATIONS) == 1
    assert echo_ids(llm.calls[0].messages) == [str(with_ctx.id)]

    rows_by_edge = await llm_rows(db_session, [with_ctx.id, without_ctx.id, raw_only.id])
    keys = await type_keys(db_session, [r for rows in rows_by_edge.values() for r in rows])
    for edge in (without_ctx, raw_only):
        rows = rows_by_edge[edge.id]
        assert len(rows) == 1
        assert keys[rows[0].id] == "background"
        assert rows[0].confidence == DEFAULT_BACKGROUND_CONFIDENCE == 0.2
        assert rows[0].rationale == NO_CONTEXT_RATIONALE
        assert rows[0].source is ClassificationSource.LLM
        assert rows[0].model == DEFAULT_LLM_MODEL
    assert keys[rows_by_edge[with_ctx.id][0].id] == "uses_method"


@pytest.mark.db
async def test_missing_echoed_ids_are_retried_once_in_a_smaller_batch(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    citations = [
        await make_citation(db_session, paper, contexts=[make_context(f"Sentence {i}.")])
        for i in range(3)
    ]
    missing_id = str(citations[1].id)
    # First call omits one edge id; the retry answers it.
    llm = FakeLlmClient(
        responders={LlmTask.CLASSIFY_CITATIONS: citations_responder(omit_first_call={missing_id})}
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)

    calls = [c for c in llm.calls if c.task is LlmTask.CLASSIFY_CITATIONS]
    assert len(calls) == 2  # one initial batch + one smaller retry batch
    assert echo_ids(calls[1].messages) == [missing_id]
    assert len(echo_ids(calls[1].messages)) <= RETRY_EDGES_PER_CALL

    rows_by_edge = await llm_rows(db_session, [c.id for c in citations])
    keys = await type_keys(db_session, [r for rows in rows_by_edge.values() for r in rows])
    for citation in citations:
        assert keys[rows_by_edge[citation.id][0].id] == "uses_method"


@pytest.mark.db
async def test_missing_echoed_ids_persist_after_retry_default_to_background(
    db_session: AsyncSession,
) -> None:
    """The retry happens once only: an edge the model never answers becomes background."""
    paper = await make_paper(db_session)
    citations = [
        await make_citation(db_session, paper, contexts=[make_context(f"Sentence {i}.")])
        for i in range(2)
    ]
    always_missing = str(citations[0].id)

    def responder(messages: Sequence[LlmMessage], output_model: type[BaseModel]) -> BaseModel:
        # The model never echoes ``always_missing`` (on a single-edge batch it answers with a
        # wrong id instead, since the output schema requires at least one edge).
        ids = [i for i in echo_ids(messages) if i != always_missing]
        if not ids:
            ids = ["wrong-id"]
        return ClassifyCitationsOutput(
            edges=[
                CitationEdgeClassification(
                    edge_id=i, types=["uses_data"], confidence=0.7, rationale="r"
                )
                for i in ids
            ]
        )

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: responder})
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)
    assert call_count(llm, LlmTask.CLASSIFY_CITATIONS) == 2  # initial + single retry

    rows_by_edge = await llm_rows(db_session, [c.id for c in citations])
    keys = await type_keys(db_session, [r for rows in rows_by_edge.values() for r in rows])
    assert keys[rows_by_edge[citations[1].id][0].id] == "uses_data"
    fallback = rows_by_edge[citations[0].id][0]
    assert keys[fallback.id] == "background"
    assert fallback.confidence == DEFAULT_BACKGROUND_CONFIDENCE
    assert fallback.rationale == FALLBACK_RATIONALE


@pytest.mark.db
async def test_unknown_echoed_ids_are_ignored(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    citation = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We cite A.")]
    )
    llm = FakeLlmClient(
        responders={LlmTask.CLASSIFY_CITATIONS: citations_responder(extra_unknown=True)}
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)
    rows_by_edge = await llm_rows(db_session, [citation.id])
    assert len(rows_by_edge[citation.id]) == 1  # the bogus echo created no row


@pytest.mark.db
async def test_unknown_answer_types_fall_back_to_background(db_session: AsyncSession) -> None:
    """The per-run output model constrains ``types`` to the active keys as an enum, so a validating
    client rejects unknown keys before they reach the sub-step; the server-side backstop (unknown
    type keys fall back to ``background`` at low confidence) is still exercised here with a
    non-validating stub client."""
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    citation = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We cite A.")]
    )
    llm = cast(
        "LlmClient",
        _NonValidatingLlmClient(
            {LlmTask.CLASSIFY_CITATIONS: citations_responder(types=("not_a_type",))}
        ),
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)
    rows = (await llm_rows(db_session, [citation.id]))[citation.id]
    keys = await type_keys(db_session, rows)
    assert len(rows) == 1
    assert keys[rows[0].id] == "background"
    assert rows[0].confidence == DEFAULT_BACKGROUND_CONFIDENCE


@pytest.mark.db
async def test_multi_label_rows_per_edge(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    citation = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We extend A and compare.")]
    )
    llm = FakeLlmClient(
        responders={
            LlmTask.CLASSIFY_CITATIONS: citations_responder(types=("builds_on", "compares_against"))
        }
    )
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)
    rows = (await llm_rows(db_session, [citation.id]))[citation.id]
    keys = sorted((await type_keys(db_session, rows)).values())
    assert keys == ["builds_on", "compares_against"]
    assert all(r.source is ClassificationSource.LLM for r in rows)


@pytest.mark.db
async def test_human_rows_kept_and_llm_rows_replaced_and_stale_cleared(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    citation = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We use A's dataset.")]
    )
    types = {t.key: t for t in (await db_session.execute(select(CitationType))).scalars().all()}
    human_row = CitationClassification(
        citation_id=citation.id,
        citation_type_id=types["uses_data"].id,
        confidence=1.0,
        rationale="human override",
        source=ClassificationSource.HUMAN,
    )
    old_llm_row = CitationClassification(
        citation_id=citation.id,
        citation_type_id=types["background"].id,
        confidence=0.3,
        rationale="old",
        source=ClassificationSource.LLM,
        model="old-model",
        prompt_version="classify_citations@v0|citation_types@v0",
        citation_type_version=0,
        stale=True,
    )
    db_session.add_all([human_row, old_llm_row])
    await db_session.flush()

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    assert await substep.is_current(ctx) is False  # stale + wrong versions
    await substep.run(ctx)

    all_rows = (await llm_rows(db_session, [citation.id]))[citation.id]
    assert len(all_rows) == 2
    human = next(r for r in all_rows if r.source is ClassificationSource.HUMAN)
    assert human.id == human_row.id  # untouched
    assert human.confidence == 1.0 and human.rationale == "human override"
    new_llm = next(r for r in all_rows if r.source is ClassificationSource.LLM)
    assert new_llm.id != old_llm_row.id  # replaced, stale cleared
    assert new_llm.stale is False
    assert new_llm.model == DEFAULT_LLM_MODEL
    assert (await type_keys(db_session, [new_llm]))[new_llm.id] == "uses_method"
    assert await substep.is_current(ctx) is True


@pytest.mark.db
async def test_skip_when_current_makes_no_second_calls(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    citations = [
        await make_citation(db_session, paper, contexts=[make_context(f"S{i}.")]) for i in range(3)
    ]
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx)
    assert call_count(llm, LlmTask.CLASSIFY_CITATIONS) == 1
    assert await substep.is_current(ctx) is True

    async def fingerprint() -> set[tuple[str, str, float]]:
        rows = await llm_rows(db_session, [c.id for c in citations])
        keys = await type_keys(db_session, [r for rs in rows.values() for r in rs])
        return {
            (str(cid), keys[r.id], float(r.confidence or 0.0))
            for cid, rs in rows.items()
            for r in rs
        }

    before = await fingerprint()
    await substep.run(ctx)  # the orchestrator skips when current; a direct run is idempotent
    assert call_count(llm, LlmTask.CLASSIFY_CITATIONS) == 2
    assert await fingerprint() == before


@pytest.mark.db
async def test_not_current_when_model_setting_changes(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    await make_citation(db_session, paper, cited=cited, contexts=[make_context("s")])
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx)
    assert await substep.is_current(ctx) is True

    row = await db_session.get(Setting, SettingKey.LLM_MODELS)
    assert row is not None
    value = dict(row.value)
    value[LlmTask.CLASSIFY_CITATIONS.value] = "mistral/some-other-model"
    row.value = value
    await db_session.flush()
    assert await substep.is_current(ctx) is False


@pytest.mark.db
async def test_not_current_when_taxonomy_version_bumps(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    await make_citation(db_session, paper, cited=cited, contexts=[make_context("s")])
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    substep = ClassifyCitationsSubstep()
    await substep.run(ctx)
    assert await substep.is_current(ctx) is True

    old = (
        await db_session.execute(
            select(CitationType).where(
                CitationType.key == "uses_method", CitationType.active.is_(True)
            )
        )
    ).scalar_one()
    old.active = False
    db_session.add(
        CitationType(
            key="uses_method",
            name=old.name,
            description=old.description,
            prompt_hint=old.prompt_hint,
            active=True,
            version=old.version + 1,
        )
    )
    await db_session.flush()
    assert await substep.is_current(ctx) is False


@pytest.mark.db
async def test_prompt_contains_contexts_a_metadata_intent_and_b_type(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session, title="Paper B", abstract="B abstract.")
    cited = await make_paper(db_session, title="Cited A", abstract="A abstract.")
    await make_citation(
        db_session,
        paper,
        cited=cited,
        contexts=[make_context("We train on A's corpus.", kind="methods", page=7)],
    )
    # (a second, auto-created edge carries the S2 dict contexts)
    # B's effective type (llm row) is rendered into the prompt
    method = (
        await db_session.execute(select(PaperType).where(PaperType.key == "method"))
    ).scalar_one()
    db_session.add(
        PaperClassification(
            paper_id=paper.id,
            primary_type_id=method.id,
            confidence=0.8,
            rationale="r",
            source=ClassificationSource.LLM,
            model=DEFAULT_LLM_MODEL,
            prompt_version="classify_type@v1|paper_types@v1",
            paper_type_version=1,
        )
    )
    # S2-style dict contexts on a second edge carry the intent hint
    await make_citation(
        db_session,
        paper,
        contexts={"s2": {"contexts": ["Related work."], "intents": ["background"]}},
    )
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    ctx = make_ctx(db_session, paper.id, llm)
    await ClassifyCitationsSubstep().run(ctx)

    call = llm.calls[0]
    system = call.messages[0]["content"]
    user = call.messages[-1]["content"]
    assert "uses_method" in system and "background" in system  # taxonomy rendered
    assert "Paper B" in user and "B abstract." in user
    assert "B's type: method" in user  # effective type of B
    assert "A's title: Cited A" in user and "A abstract." in user
    assert "We train on A's corpus." in user and "[methods, p. 7]" in user
    assert "External intent hint: background" in user
    assert "Related work." in user
    citation_rows = (
        (
            await db_session.execute(
                select(Citation).where(Citation.citing_id == paper.id).order_by(Citation.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert sorted(echo_ids(call.messages)) == sorted(str(c.id) for c in citation_rows)
    assert call.paper_id == paper.id
    # The output model is built per run with the active citation-type keys as an enum.
    edge_schema = call.output_model.model_json_schema()["$defs"]["CitationEdgeClassification"]
    type_enum = edge_schema["properties"]["types"]["items"]["enum"]
    active_rows = (
        (await db_session.execute(select(CitationType).where(CitationType.active.is_(True))))
        .scalars()
        .all()
    )
    assert sorted(type_enum) == sorted(t.key for t in active_rows)
    # Per-key taxonomy entries in the composite prompt_version (one per active citation type,
    # like classify_type's paper_types entries), so a new active key is detected as a change.
    assert call.prompt_version.startswith("classify_citations@v1|citation_types:")
    assert "citation_types:background@v1" in call.prompt_version
    assert "citation_types:uses_method@v1" in call.prompt_version


@pytest.mark.db
async def test_llm_unavailable_propagates_and_writes_nothing(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    cited = await make_paper(db_session, title="Cited A")
    citation = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We cite A.")]
    )
    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    llm.unavailable = 1
    ctx = make_ctx(db_session, paper.id, llm)
    with pytest.raises(LlmUnavailable):
        await ClassifyCitationsSubstep().run(ctx)
    assert (await llm_rows(db_session, [citation.id])) == {}


@pytest.mark.db
async def test_incoming_citations_of_other_papers_are_untouched(db_session: AsyncSession) -> None:
    """Only B's outgoing edges are classified; another paper's edges keep their rows."""
    paper = await make_paper(db_session)
    other = await make_paper(db_session, title="Other citing paper")
    cited = await make_paper(db_session, title="Cited A")
    edge = await make_citation(
        db_session, paper, cited=cited, contexts=[make_context("We cite A.")]
    )
    other_edge = await make_citation(
        db_session, other, cited=cited, contexts=[make_context("Other cites A.")]
    )
    types = {t.key: t for t in (await db_session.execute(select(CitationType))).scalars().all()}
    db_session.add(
        CitationClassification(
            citation_id=other_edge.id,
            citation_type_id=types["supports"].id,
            confidence=0.5,
            source=ClassificationSource.LLM,
            model=DEFAULT_LLM_MODEL,
            prompt_version="classify_citations@v1|citation_types@v1",
            citation_type_version=1,
        )
    )
    await db_session.flush()

    llm = FakeLlmClient(responders={LlmTask.CLASSIFY_CITATIONS: citations_responder()})
    await ClassifyCitationsSubstep().run(make_ctx(db_session, paper.id, llm))

    rows = await llm_rows(db_session, [edge.id, other_edge.id])
    keys = await type_keys(db_session, [r for rs in rows.values() for r in rs])
    assert keys[rows[other_edge.id][0].id] == "supports"  # untouched
    assert keys[rows[edge.id][0].id] == "uses_method"
