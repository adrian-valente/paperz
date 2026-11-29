"""T22: paper detail's sprint-2 fields, the type override (PATCH /papers/{id}), reprocess
(POST /papers/{id}/reprocess), and the citations list (types, contexts, overrides).

All tests run against the per-worktree Postgres inside a rolled-back transaction, with the
routes' session overridden to the ``db`` fixture (same pattern as ``test_api_papers.py``).
"""

from uuid import UUID

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
    SectionKind,
    SourceName,
)
from paperz.contracts.pipeline import StepName
from paperz.models.analysis import PaperClassification
from paperz.models.queue import QueueItem
from paperz.schemas.analysis import AnalysisStatus
from paperz.schemas.papers import CitationEdge, PaperDetail, PaperListResponse
from tests.test_api_s2_support import (
    make_artifact,
    make_citation,
    make_citation_classification,
    make_citation_type,
    make_classification,
    make_paper,
    make_paper_type,
    make_queue_item,
    make_section,
    make_summary,
)
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _clear_t17_seeded_taxonomy(db: AsyncSession) -> None:
    """T17's migration 0008 seeds version-1 active rows into ``paper_types`` / ``citation_types``
    / ``prompt_templates``. These tests create their own taxonomy rows with the same keys, so each
    test starts from empty tables (the outer transaction rolls the delete back)."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db.execute(text(f"DELETE FROM {table}"))


PAPER = UUID("11111111-1111-4111-8111-111111111111")


# --------------------------------------------------------------------------- detail
# ---------------------------------------------------------------------------


async def test_detail_renders_classification_summary_sections_and_status(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db, title="Attention")
    method = await make_paper_type(db, "method")
    observation = await make_paper_type(db, "observation")
    await make_classification(
        db, paper, method, secondary=[observation], paper_type_version=1, prompt_version="v3"
    )
    await make_summary(
        db,
        paper,
        method,
        content={"problem": "p", "key_idea": "k", "evaluation": "e", "contributions": ["c1"]},
        paper_type_version=1,
        prompt_version="v2",
    )
    await make_section(db, paper, 0, SectionKind.ABSTRACT)
    await make_section(db, paper, 1, SectionKind.METHODS)
    await make_artifact(
        db,
        paper,
        ArtifactKind.CODE,
        url="https://github.com/x/y",
        source=SourceName.REGEX_EXTRACTED,
        label="code",
    )
    await make_artifact(
        db, paper, ArtifactKind.PDF, storage_key="pdf/ab/c.pdf", source=SourceName.UPLOAD
    )

    response = await client.get(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.analysis_status is AnalysisStatus.DONE
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.LLM
    assert detail.classification.primary.key == "method"
    assert [t.key for t in detail.classification.secondary] == ["observation"]
    assert detail.classification.llm_suggestion is None
    assert detail.classification.model == "mistral/mistral-large-4"
    assert detail.classification.prompt_version == 3
    assert detail.summary is not None
    assert detail.summary.type_key == "method"
    assert detail.summary.type_version == 1
    # fields follow the type schema's order, then extra content keys (contributions separate)
    assert [f.key for f in detail.summary.fields] == ["problem", "key_idea", "evaluation"]
    assert [f.label for f in detail.summary.fields] == ["Problem", "Key idea", "Evaluation"]
    assert detail.summary.fields[0].value == "p"
    assert detail.summary.tldr == "A tldr."
    assert detail.summary.contributions == ["c1"]
    assert detail.summary.prompt_version == 2
    assert [s.kind for s in detail.sections] == [SectionKind.ABSTRACT, SectionKind.METHODS]
    assert set(detail.artifacts_by_kind) == {ArtifactKind.CODE, ArtifactKind.PDF}
    assert len(detail.artifacts) == 2


async def test_detail_unknown_paper_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (await client.get(f"/api/v1/papers/{PAPER}")).status_code == 404


async def test_detail_human_override_shows_llm_suggestion(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    method = await make_paper_type(db, "method")
    observation = await make_paper_type(db, "observation")
    await make_classification(db, paper, method)  # llm row
    await make_classification(
        db, paper, observation, source=ClassificationSource.HUMAN, confidence=1.0, rationale="mine"
    )
    response = await client.get(f"/api/v1/papers/{paper.id}")
    detail = PaperDetail.model_validate(response.json())
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.HUMAN
    assert detail.classification.primary.key == "observation"
    assert detail.classification.rationale == "mine"
    assert detail.classification.llm_suggestion is not None
    assert detail.classification.llm_suggestion.primary.key == "method"


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (None, AnalysisStatus.NOT_STARTED),
        ("stale_classification", AnalysisStatus.STALE),
        ("stale_summary", AnalysisStatus.STALE),
        ("running", AnalysisStatus.RUNNING),
        ("failed", AnalysisStatus.FAILED),
    ],
)
async def test_detail_analysis_status(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    setup: str | None,
    expected: AnalysisStatus,
) -> None:
    paper = await make_paper(db)
    method = await make_paper_type(db, "method")
    if setup == "stale_classification":
        await make_classification(db, paper, method, stale=True)
    elif setup == "stale_summary":
        await make_classification(db, paper, method)
        await make_summary(db, paper, method, stale=True)
    elif setup == "running":
        await make_classification(db, paper, method)
        await make_queue_item(
            db, paper, state=QueueItemState.RUNNING, current_step=StepName.ANALYZE
        )
    elif setup == "failed":
        paper.status = PaperStatus.FAILED
        paper.last_completed_step = StepName.PARSE
        await db.flush()
        await db.refresh(paper)
    response = await client.get(f"/api/v1/papers/{paper.id}")
    detail = PaperDetail.model_validate(response.json())
    assert detail.analysis_status is expected


async def test_list_papers_carries_primary_type_in_one_response(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    classified = await make_paper(db, title="Classified")
    await make_paper(db, title="Other")
    method = await make_paper_type(db, "method")
    await make_classification(db, classified, method)
    response = await client.get("/api/v1/papers")
    listing = PaperListResponse.model_validate(response.json())
    by_title = {item.title: item for item in listing.items}
    assert by_title["Classified"].primary_type is not None
    assert by_title["Classified"].primary_type.key == "method"
    assert by_title["Other"].primary_type is None


# --------------------------------------------------------------------------- PATCH /papers/{id}
# ---------------------------------------------------------------------------


async def test_patch_paper_writes_human_row_and_keeps_llm_row(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    method = await make_paper_type(db, "method")
    await make_paper_type(db, "observation")
    llm_row = await make_classification(db, paper, method)

    response = await client.patch(
        f"/api/v1/papers/{paper.id}",
        json={
            "primary_type": "observation",
            "secondary_types": ["method"],
            "rationale": "It is empirical.",
        },
    )
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.HUMAN
    assert detail.classification.primary.key == "observation"
    assert detail.classification.confidence == 1.0  # human default
    assert [t.key for t in detail.classification.secondary] == ["method"]
    assert detail.classification.llm_suggestion is not None
    assert detail.classification.llm_suggestion.primary.key == "method"

    rows = (
        (
            await db.execute(
                select(PaperClassification).where(PaperClassification.paper_id == paper.id)
            )
        )
        .scalars()
        .all()
    )
    assert {r.source for r in rows} == {ClassificationSource.LLM, ClassificationSource.HUMAN}
    llm_after = next(r for r in rows if r.source is ClassificationSource.LLM)
    assert llm_after.primary_type_id == llm_row.primary_type_id  # untouched

    # clearing the override makes the LLM classification effective again
    response = await client.patch(f"/api/v1/papers/{paper.id}", json={"primary_type": None})
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.LLM
    assert detail.classification.primary.key == "method"
    assert detail.classification.llm_suggestion is None


async def test_patch_paper_404s_and_validations(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (
        await client.patch(f"/api/v1/papers/{PAPER}", json={"primary_type": "method"})
    ).status_code == 404
    paper = await make_paper(db)
    await make_paper_type(db, "method")
    # unknown type key
    response = await client.patch(f"/api/v1/papers/{paper.id}", json={"primary_type": "nope"})
    assert response.status_code == 404
    # confidence out of range
    response = await client.patch(
        f"/api/v1/papers/{paper.id}", json={"primary_type": "method", "confidence": 2.0}
    )
    assert response.status_code == 422
    # secondary without primary
    response = await client.patch(
        f"/api/v1/papers/{paper.id}", json={"secondary_types": ["method"]}
    )
    assert response.status_code == 422


# --------------------------------------------------------------------------- reprocess
# ---------------------------------------------------------------------------


async def test_reprocess_enqueues_reprocess_item_with_steps_subset(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    response = await client.post(
        f"/api/v1/papers/{paper.id}/reprocess", json={"steps": ["analyze", "parse"]}
    )
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.queue is not None
    assert detail.queue.kind is QueueItemKind.REPROCESS
    assert detail.queue.priority == 80
    assert detail.queue.state is QueueItemState.QUEUED

    item = (await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))).scalar_one()
    assert item.kind is QueueItemKind.REPROCESS
    assert item.priority == 80
    assert item.start_step is StepName.PARSE  # first requested step in pipeline order
    assert item.steps == [StepName.PARSE, StepName.ANALYZE]  # normalized to pipeline order
    assert item.enqueued_by is not None


async def test_reprocess_all_steps_leaves_steps_null(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    response = await client.post(f"/api/v1/papers/{paper.id}/reprocess", json={})
    assert response.status_code == 200
    item = (await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))).scalar_one()
    assert item.steps is None
    assert item.start_step is None  # DEFAULT_START_STEP of a reprocess item


async def test_reprocess_404_and_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (await client.post(f"/api/v1/papers/{PAPER}/reprocess", json={})).status_code == 404
    paper = await make_paper(db)
    await make_queue_item(db, paper, state=QueueItemState.RUNNING, current_step=StepName.PARSE)
    response = await client.post(f"/api/v1/papers/{paper.id}/reprocess", json={})
    assert response.status_code == 409


# --------------------------------------------------------------------------- citations list
# ---------------------------------------------------------------------------


async def test_citations_list_types_contexts_and_filter(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    citing = await make_paper(db, title="Citing")
    cited = await make_paper(db, title="Cited")
    uses_method = await make_citation_type(db, "uses_method")
    builds_on = await make_citation_type(db, "builds_on")
    contexts = [
        {
            "sentence": "We adopt ResNet blocks.",
            "section_kind": "methods",
            "page": 4,
            "source": "grobid",
        },
        {
            "sentence": "Following prior work.",
            "section_kind": "intro",
            "page": 1,
            "source": "grobid",
        },
    ]
    edge = await make_citation(db, citing, cited, contexts=contexts, sources=["s2", "grobid"])
    await make_citation_classification(db, edge, builds_on)  # llm
    await make_citation_classification(
        db, edge, uses_method, source=ClassificationSource.HUMAN, confidence=1.0
    )
    other_edge = await make_citation(db, citing, await make_paper(db, title="Other cited"))
    await make_citation_classification(db, other_edge, builds_on)
    await make_citation(db, citing, None, raw_reference="Doe et al. 2020")

    response = await client.get(
        f"/api/v1/papers/{citing.id}/citations", params={"direction": "out"}
    )
    assert response.status_code == 200
    edges = [CitationEdge.model_validate(e) for e in response.json()["items"]]
    assert len(edges) == 3
    by_id = {e.id: e for e in edges}
    main = by_id[edge.id]
    assert main.kind.value == "library"
    assert [t.key for t in main.types] == ["uses_method"]  # human wins
    assert main.types[0].source is ClassificationSource.HUMAN
    assert main.human_override is True
    assert [t.key for t in main.llm_suggestion] == ["builds_on"]
    assert main.contexts == ["We adopt ResNet blocks.", "Following prior work."]
    assert main.context_details[0].sentence == "We adopt ResNet blocks."
    assert main.context_details[0].section_kind is SectionKind.METHODS
    assert main.context_details[0].page == 4
    assert main.sources == [SourceName.S2]  # "grobid" is not a SourceName: skipped, not fatal
    unresolved = next(e for e in edges if e.cited is None)
    assert unresolved.kind.value == "unresolved"
    assert unresolved.raw_reference == "Doe et al. 2020"

    # types filter keeps only edges classified with the key (either source)
    response = await client.get(
        f"/api/v1/papers/{citing.id}/citations",
        params={"direction": "out", "types": ["uses_method"]},
    )
    edges = [CitationEdge.model_validate(e) for e in response.json()["items"]]
    assert {e.id for e in edges} == {edge.id}
    response = await client.get(
        f"/api/v1/papers/{citing.id}/citations", params={"direction": "out", "types": ["builds_on"]}
    )
    assert {CitationEdge.model_validate(e).id for e in response.json()["items"]} == {
        edge.id,
        other_edge.id,
    }

    # direction=in lists the in-library citers of the cited paper
    response = await client.get(f"/api/v1/papers/{cited.id}/citations", params={"direction": "in"})
    edges = [CitationEdge.model_validate(e) for e in response.json()["items"]]
    assert len(edges) == 1 and edges[0].citing.id == citing.id and edges[0].cited is not None
    assert edges[0].cited.id == cited.id


async def test_citations_unknown_paper_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (await client.get(f"/api/v1/papers/{PAPER}/citations")).status_code == 404


# --------------------------------------------------------------------------- PATCH /citations/{id}
# ---------------------------------------------------------------------------


async def test_patch_citation_replaces_human_rows(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    citing = await make_paper(db, title="Citing")
    cited = await make_paper(db, title="Cited")
    edge = await make_citation(db, citing, cited)
    uses_method = await make_citation_type(db, "uses_method")
    builds_on = await make_citation_type(db, "builds_on")
    await make_citation_classification(db, edge, uses_method)  # llm row stays
    await make_citation_classification(
        db, edge, builds_on, source=ClassificationSource.HUMAN, confidence=0.9
    )  # replaced

    response = await client.patch(
        f"/api/v1/citations/{edge.id}",
        json={"types": ["uses_method"], "rationale": "Adopts the method."},
    )
    assert response.status_code == 200
    out = CitationEdge.model_validate(response.json())
    assert out.id == edge.id
    assert out.human_override is True
    assert [t.key for t in out.types] == ["uses_method"]
    assert out.types[0].source is ClassificationSource.HUMAN
    assert out.types[0].confidence == 1.0
    assert out.types[0].rationale == "Adopts the method."
    assert [t.key for t in out.llm_suggestion] == ["uses_method"]  # the llm row is untouched

    from sqlalchemy import select

    from paperz.models.analysis import CitationClassification

    rows = (
        (
            await db.execute(
                select(CitationClassification).where(CitationClassification.citation_id == edge.id)
            )
        )
        .scalars()
        .all()
    )
    human = [r for r in rows if r.source is ClassificationSource.HUMAN]
    assert len(human) == 1 and human[0].citation_type_id == uses_method.id


async def test_patch_citation_404s_and_422(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    citation_id = UUID("22222222-2222-4222-8222-222222222222")
    assert (
        await client.patch(f"/api/v1/citations/{citation_id}", json={"types": ["background"]})
    ).status_code == 404
    citing = await make_paper(db)
    cited = await make_paper(db)
    edge = await make_citation(db, citing, cited)
    await make_citation_type(db, "uses_method")
    assert (
        await client.patch(f"/api/v1/citations/{edge.id}", json={"types": ["nope"]})
    ).status_code == 404
    assert (
        await client.patch(f"/api/v1/citations/{edge.id}", json={"types": []})
    ).status_code == 422
