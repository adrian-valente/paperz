"""T19 (sprint 2): the stub routes of the sprint-2 contract — auth (``CurrentUser`` /
``AdminUser``), realistic example payloads that validate against the response models, and the
queue overview's ``estimated_cost_usd`` (null until T22). The real implementations land in T22;
here we pin the contract: paths, models, status codes and the shape of the examples.

All tests run against the per-worktree Postgres inside a rolled-back transaction (the app's
lifespan needs it), same fixtures as ``test_api_papers.py``.
"""

import uuid
from collections.abc import Iterator
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    LlmTask,
    PaperStatus,
    QueueItemKind,
    SourceName,
    UserRole,
)
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.models.papers import Artifact, Paper
from paperz.schemas.admin import (
    BulkReprocessResponse,
    CitationTypeListResponse,
    LlmModelsOut,
    PaperTypeListResponse,
    PromptTemplateListResponse,
    PromptVersionListResponse,
    ReprocessEstimate,
    UsageResponse,
)
from paperz.schemas.analysis import AnalysisStatus
from paperz.schemas.citations import CitationPatchRequest
from paperz.schemas.graph import GRAPH_NODE_CAP, LocalGraphResponse
from paperz.schemas.papers import (
    CitationEdge,
    PaperDetail,
    PaperPatchRequest,
)
from paperz.schemas.queue import QueueOverview
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

PAPER = UUID("11111111-1111-4111-8111-111111111111")
CITATION = UUID("22222222-2222-4222-8222-222222222222")


@pytest.fixture
def member(api_app: FastAPI) -> Iterator[None]:
    """A non-admin authenticated caller, for the ``AdminUser`` 403 tests."""
    member_user = AuthenticatedUser(
        id=uuid.uuid4(),
        email="grace@example.com",
        name="Grace Hopper",
        role=UserRole.MEMBER,
        via="token",
    )
    api_app.dependency_overrides[current_user] = lambda: member_user
    yield
    api_app.dependency_overrides.pop(current_user, None)


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_s2_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.patch(f"/api/v1/papers/{PAPER}", json={})).status_code == 401
    assert (await client.post(f"/api/v1/papers/{PAPER}/reprocess", json={})).status_code == 401
    assert (
        await client.patch(f"/api/v1/citations/{CITATION}", json={"types": ["background"]})
    ).status_code == 401
    assert (
        await client.get("/api/v1/graph/local", params={"center": str(PAPER)})
    ).status_code == 401
    assert (await client.get("/api/v1/admin/taxonomy/paper-types")).status_code == 401
    assert (await client.get("/api/v1/admin/prompts")).status_code == 401
    assert (await client.get("/api/v1/admin/models")).status_code == 401
    assert (await client.get("/api/v1/admin/usage")).status_code == 401
    assert (
        await client.post("/api/v1/admin/reprocess", json={"filter": "stale"})
    ).status_code == 401
    assert (
        await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "stale"})
    ).status_code == 401


ADMIN_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("get", "/api/v1/admin/taxonomy/paper-types", None),
    ("put", "/api/v1/admin/taxonomy/paper-types/method", {"description": "x"}),
    ("post", "/api/v1/admin/taxonomy/paper-types/method/activate", {"version": 1}),
    ("get", "/api/v1/admin/taxonomy/citation-types", None),
    ("put", "/api/v1/admin/taxonomy/citation-types/uses_method", {"description": "x"}),
    ("post", "/api/v1/admin/taxonomy/citation-types/uses_method/activate", {"version": 1}),
    ("get", "/api/v1/admin/prompts", None),
    ("get", "/api/v1/admin/prompts/summarize/versions", None),
    ("put", "/api/v1/admin/prompts/summarize", {"system": "s", "user": "u"}),
    ("post", "/api/v1/admin/prompts/summarize/activate", {"version": 1}),
    ("get", "/api/v1/admin/models", None),
    ("put", "/api/v1/admin/models/summarize", {"model": "mistral/mistral-small"}),
    ("post", "/api/v1/admin/reprocess", {"filter": "all"}),
    ("post", "/api/v1/admin/reprocess/estimate", {"filter": "all"}),
    ("get", "/api/v1/admin/usage", None),
]


async def test_admin_routes_reject_members(client: httpx.AsyncClient, member: None) -> None:
    for method, path, body in ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, f"{method.upper()} {path}: {response.status_code}"


async def test_admin_routes_accept_admin(client: httpx.AsyncClient, authed: None) -> None:
    for method, path, body in ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 200, (
            f"{method.upper()} {path}: {response.status_code} {response.text}"
        )


# --------------------------------------------------------------------------- paper stubs
# ---------------------------------------------------------------------------


async def test_patch_paper_stub_returns_overridden_example(
    client: httpx.AsyncClient, authed: None
) -> None:
    body = PaperPatchRequest(primary_type="method", rationale="It is a method paper.")
    response = await client.patch(f"/api/v1/papers/{PAPER}", json=body.model_dump())
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.id == PAPER
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.HUMAN
    assert detail.classification.primary.key == "method"
    assert detail.classification.llm_suggestion is not None
    assert detail.classification.llm_suggestion.primary.key == "observation"
    assert detail.summary is not None
    assert detail.summary.type_key == "method"
    assert [f.key for f in detail.summary.fields] == [
        "problem",
        "key_idea",
        "evaluation",
        "code_availability",
    ]
    assert detail.summary.tldr and detail.summary.contributions
    assert [s.kind.value for s in detail.sections] == [
        "abstract",
        "intro",
        "methods",
        "results",
        "discussion",
    ]
    assert detail.analysis_status is AnalysisStatus.DONE
    # artifacts grouped by kind contain exactly the flat list's items
    assert detail.artifacts_by_kind
    flat = [a for items in detail.artifacts_by_kind.values() for a in items]
    assert sorted(a.id for a in flat) == sorted(a.id for a in detail.artifacts)
    assert set(detail.artifacts_by_kind) == {
        ArtifactKind.LANDING_URL,
        ArtifactKind.PDF,
        ArtifactKind.DATASET,
        ArtifactKind.CODE,
    }


async def test_patch_paper_without_override_has_llm_classification(
    client: httpx.AsyncClient, authed: None
) -> None:
    response = await client.patch(f"/api/v1/papers/{PAPER}", json={})
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.classification is not None
    assert detail.classification.source is ClassificationSource.LLM
    assert detail.classification.llm_suggestion is None


async def test_patch_paper_rejects_bad_confidence(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.patch(
        f"/api/v1/papers/{PAPER}", json={"primary_type": "method", "confidence": 2.0}
    )
    assert response.status_code == 422


async def test_reprocess_paper_stub_returns_running_reprocess_item(
    client: httpx.AsyncClient, authed: None
) -> None:
    response = await client.post(
        f"/api/v1/papers/{PAPER}/reprocess", json={"steps": ["parse", "analyze"]}
    )
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.queue is not None
    assert detail.queue.kind is QueueItemKind.REPROCESS
    assert detail.queue.priority == 80
    assert detail.queue.state.value == "running"
    assert detail.analysis_status is AnalysisStatus.RUNNING


async def test_reprocess_paper_accepts_empty_steps(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post(f"/api/v1/papers/{PAPER}/reprocess", json={})
    assert response.status_code == 200


async def test_paper_detail_real_route_returns_s2_defaults(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The T8b detail route keeps working with the additive fields at their defaults, and
    groups artifacts by kind."""
    paper = Paper(title="A paper", status=PaperStatus.READY)
    db.add(paper)
    await db.flush()
    db.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url="https://x.example",
            source=SourceName.S2,
        )
    )
    db.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            storage_key="pdf/ab/cd/x.pdf",
            source=SourceName.UPLOAD,
        )
    )
    await db.flush()
    response = await client.get(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.analysis_status is AnalysisStatus.NOT_STARTED
    assert detail.classification is None
    assert detail.summary is None
    assert detail.sections == []
    assert set(detail.artifacts_by_kind) == {ArtifactKind.LANDING_URL, ArtifactKind.PDF}
    assert len(detail.artifacts) == 2


async def test_list_citations_accepts_types_filter(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """``?types=`` is part of the T19 contract on the existing citations route (T22 implements
    the filtering; until then the parameter is accepted)."""
    paper = Paper(title="A paper", status=PaperStatus.READY)
    db.add(paper)
    await db.flush()
    response = await client.get(
        f"/api/v1/papers/{paper.id}/citations",
        params={"direction": "out", "types": ["uses_method", "builds_on"]},
    )
    assert response.status_code == 200
    assert response.json()["items"] == []


# --------------------------------------------------------------------------- citation stub
# ---------------------------------------------------------------------------


async def test_patch_citation_stub_returns_overridden_edge(
    client: httpx.AsyncClient, authed: None
) -> None:
    body = CitationPatchRequest(types=["uses_method"], rationale="Adopts ResNet blocks.")
    response = await client.patch(f"/api/v1/citations/{CITATION}", json=body.model_dump())
    assert response.status_code == 200
    edge = CitationEdge.model_validate(response.json())
    assert edge.id == CITATION
    assert edge.human_override is True
    assert [t.key for t in edge.types] == ["uses_method"]
    assert edge.types[0].source is ClassificationSource.HUMAN
    assert edge.llm_suggestion and edge.llm_suggestion[0].source is ClassificationSource.LLM
    assert edge.cited is not None and edge.cited.primary_type is not None
    assert edge.cited.primary_type.key == "method"
    assert len(edge.context_details) == 2
    assert edge.context_details[0].section_kind is not None
    assert edge.context_details[0].page == 4
    assert edge.contexts == [c.sentence for c in edge.context_details]


async def test_patch_citation_rejects_empty_types(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.patch(f"/api/v1/citations/{CITATION}", json={"types": []})
    assert response.status_code == 422


# --------------------------------------------------------------------------- graph stub
# ---------------------------------------------------------------------------


async def test_graph_local_ego_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/graph/local", params={"center": str(PAPER), "hops": 2})
    assert response.status_code == 200
    graph = LocalGraphResponse.model_validate(response.json())
    assert len(graph.nodes) == 3
    assert len(graph.edges) == 2
    assert graph.truncated is False
    assert graph.node_cap == GRAPH_NODE_CAP
    assert all(n.primary_type is not None for n in graph.nodes)
    assert all(e.types for e in graph.edges)
    # edge direction: citing -> cited
    node_ids = {n.id for n in graph.nodes}
    assert all(e.source in node_ids and e.target in node_ids for e in graph.edges)


async def test_graph_local_library_scope_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/graph/local", params={"scope": "library"})
    assert response.status_code == 200
    LocalGraphResponse.model_validate(response.json())


async def test_graph_local_ego_requires_center(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/graph/local")
    assert response.status_code == 422


async def test_graph_local_validates_hops(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/graph/local", params={"center": str(PAPER), "hops": 3})
    assert response.status_code == 422


# --------------------------------------------------------------------------- admin stubs
# ---------------------------------------------------------------------------


async def test_taxonomy_paper_types_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/admin/taxonomy/paper-types")
    assert response.status_code == 200
    listing = PaperTypeListResponse.model_validate(response.json())
    assert {t.key for t in listing.items} == {
        "observation",
        "method",
        "theory",
        "proof",
        "review",
        "opinion",
    }
    for item in listing.items:
        assert item.active is True and item.version == 1
        assert item.summary_schema["type"] == "object"
        assert item.summary_schema["properties"]


async def test_taxonomy_put_creates_version_plus_one(
    client: httpx.AsyncClient, authed: None
) -> None:
    response = await client.put(
        "/api/v1/admin/taxonomy/paper-types/method", json={"description": "A new method."}
    )
    assert response.status_code == 200
    out = response.json()
    assert out["version"] == 2
    assert out["description"] == "A new method."
    assert out["name"] == "Method / tool / algorithm"  # unchanged fields are copied

    response = await client.put(
        "/api/v1/admin/taxonomy/paper-types/custom", json={"name": "Custom", "description": "d"}
    )
    assert response.status_code == 200
    assert response.json()["version"] == 1  # new key starts at version 1


async def test_taxonomy_activate_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post(
        "/api/v1/admin/taxonomy/paper-types/method/activate", json={"version": 3}
    )
    assert response.status_code == 200
    assert response.json()["version"] == 3 and response.json()["active"] is True
    assert (
        await client.post("/api/v1/admin/taxonomy/paper-types/nope/activate", json={"version": 1})
    ).status_code == 404


async def test_taxonomy_citation_types_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/admin/taxonomy/citation-types")
    assert response.status_code == 200
    listing = CitationTypeListResponse.model_validate(response.json())
    assert {t.key for t in listing.items} == {
        "uses_data",
        "uses_method",
        "builds_on",
        "compares_against",
        "supports",
        "contradicts",
        "background",
    }
    response = await client.put(
        "/api/v1/admin/taxonomy/citation-types/uses_data", json={"prompt_hint": "hint"}
    )
    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert response.json()["prompt_hint"] == "hint"


async def test_prompts_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/admin/prompts")
    assert response.status_code == 200
    listing = PromptTemplateListResponse.model_validate(response.json())
    assert {t.task.value for t in listing.items} == {
        "classify_type",
        "summarize",
        "summarize_section_notes",
        "classify_citations",
        "extract_artifacts",
    }
    assert all(t.active and t.version == 1 for t in listing.items)

    response = await client.get("/api/v1/admin/prompts/summarize/versions")
    versions = PromptVersionListResponse.model_validate(response.json())
    assert [t.version for t in versions.items] == [2, 1]
    assert versions.items[0].active is True and versions.items[1].active is False

    response = await client.put(
        "/api/v1/admin/prompts/summarize", json={"system": "new system", "user": "new user"}
    )
    assert response.status_code == 200
    out = response.json()
    assert out["version"] == 2 and out["system"] == "new system" and out["user"] == "new user"

    response = await client.post("/api/v1/admin/prompts/summarize/activate", json={"version": 1})
    assert response.status_code == 200 and response.json()["version"] == 1

    # embed is not a chat task: no prompt template
    assert (await client.get("/api/v1/admin/prompts/embed/versions")).status_code == 404
    # invalid task value -> 422 (LlmTask enum)
    assert (await client.get("/api/v1/admin/prompts/chat/versions")).status_code == 422


async def test_models_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/admin/models")
    assert response.status_code == 200
    models = LlmModelsOut.model_validate(response.json())
    assert models.models[LlmTask.EMBED] == DEFAULT_EMBED_MODEL
    chat_models = [v for k, v in models.models.items() if k != LlmTask.EMBED]
    assert all(v == "mistral/mistral-large-4" for v in chat_models)

    response = await client.put(
        "/api/v1/admin/models/summarize", json={"model": "mistral/mistral-small"}
    )
    assert response.status_code == 200
    assert response.json() == {"task": "summarize", "model": "mistral/mistral-small"}


async def test_bulk_reprocess_stubs(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "stale"})
    assert response.status_code == 200
    estimate = ReprocessEstimate.model_validate(response.json())
    assert estimate.papers > 0
    assert estimate.estimated_cost_usd is not None and estimate.estimated_cost_usd > 0
    assert estimate.basis

    response = await client.post("/api/v1/admin/reprocess", json={"filter": "never_analyzed"})
    assert response.status_code == 200
    started = BulkReprocessResponse.model_validate(response.json())
    assert started.enqueued > 0
    assert started.filter.value == "never_analyzed"

    assert (
        await client.post("/api/v1/admin/reprocess", json={"filter": "bogus"})
    ).status_code == 422


async def test_usage_stub(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/admin/usage")
    assert response.status_code == 200
    usage = UsageResponse.model_validate(response.json())
    assert usage.group_by.value == "task"
    assert {b.key for b in usage.buckets} >= {"summarize", "classify_type", "embed"}
    assert usage.totals.calls == sum(b.calls for b in usage.buckets)
    assert usage.totals.cost_usd is not None
    assert "from" in response.json()  # serialized by alias

    response = await client.get("/api/v1/admin/usage", params={"group_by": "day"})
    usage = UsageResponse.model_validate(response.json())
    assert usage.group_by.value == "day"
    assert all(len(b.key) == 10 for b in usage.buckets)  # YYYY-MM-DD

    response = await client.get("/api/v1/admin/usage", params={"group_by": "model"})
    usage = UsageResponse.model_validate(response.json())
    assert {b.key for b in usage.buckets} == {"mistral/mistral-large-4", "mistral/mistral-embed"}

    response = await client.get(
        "/api/v1/admin/usage",
        params={"group_by": "task", "from": "2026-11-27T00:00:00Z", "to": "2026-11-29T00:00:00Z"},
    )
    assert response.status_code == 200
    assert UsageResponse.model_validate(response.json()).from_ is not None

    assert (await client.get("/api/v1/admin/usage", params={"group_by": "week"})).status_code == 422


# --------------------------------------------------------------------------- queue overview
# ---------------------------------------------------------------------------


async def test_queue_overview_estimated_cost_is_null_until_t22(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.estimated_cost_usd is None
