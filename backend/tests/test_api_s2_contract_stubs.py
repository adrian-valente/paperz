"""T19/T22 (sprint 2): the contract-level tests for the sprint-2 API that survive the T22
implementation — auth (``CurrentUser`` / ``AdminUser``), request validation (422s), and the
additive defaults on an empty database. The T19 stub-example pins were replaced by the real
implementation tests in ``test_api_s2_papers.py`` / ``test_api_s2_graph.py`` /
``test_api_s2_admin.py``; the OpenAPI drift check lives in ``test_api_s2_contract.py``.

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
from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName, UserRole
from paperz.models.papers import Artifact, Paper
from paperz.schemas.analysis import AnalysisStatus
from paperz.schemas.papers import PaperDetail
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
    ("get", "/api/v1/admin/taxonomy/citation-types", None),
    ("put", "/api/v1/admin/taxonomy/citation-types/uses_method", {"description": "x"}),
    ("get", "/api/v1/admin/prompts", None),
    ("get", "/api/v1/admin/prompts/summarize/versions", None),
    ("put", "/api/v1/admin/prompts/summarize", {"system": "s", "user": "u"}),
    ("get", "/api/v1/admin/models", None),
    ("put", "/api/v1/admin/models/summarize", {"model": "mistral/mistral-small"}),
    ("post", "/api/v1/admin/reprocess", {"filter": "all"}),
    ("post", "/api/v1/admin/reprocess/estimate", {"filter": "all"}),
    ("get", "/api/v1/admin/usage", None),
]


async def test_admin_routes_reject_members(
    client: httpx.AsyncClient, member: None, db: AsyncSession
) -> None:
    for method, path, body in ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, f"{method.upper()} {path}: {response.status_code}"


async def test_admin_routes_accept_admin(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    for method, path, body in ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 200, (
            f"{method.upper()} {path}: {response.status_code} {response.text}"
        )


# ---------------------------------------------------------- validation + defaults on empty DB


async def test_patch_paper_rejects_bad_confidence(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.patch(
        f"/api/v1/papers/{PAPER}", json={"primary_type": "method", "confidence": 2.0}
    )
    assert response.status_code == 422


async def test_patch_citation_rejects_empty_types(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.patch(f"/api/v1/citations/{CITATION}", json={"types": []})
    assert response.status_code == 422


async def test_reprocess_rejects_unknown_step(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post(f"/api/v1/papers/{PAPER}/reprocess", json={"steps": ["nope"]})
    assert response.status_code == 422


async def test_paper_detail_on_plain_paper_has_s2_defaults(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """A paper without analysis outputs gets the additive defaults (classification/summary
    None, no sections, not_started), and artifacts are grouped by kind."""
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
    paper = Paper(title="A paper", status=PaperStatus.READY)
    db.add(paper)
    await db.flush()
    response = await client.get(
        f"/api/v1/papers/{paper.id}/citations",
        params={"direction": "out", "types": ["uses_method", "builds_on"]},
    )
    assert response.status_code == 200
    assert response.json()["items"] == []


async def test_graph_local_ego_requires_center(client: httpx.AsyncClient, authed: None) -> None:
    assert (await client.get("/api/v1/graph/local")).status_code == 422


async def test_graph_local_validates_hops(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = Paper(title="A paper", status=PaperStatus.READY)
    db.add(paper)
    await db.flush()
    response = await client.get("/api/v1/graph/local", params={"center": str(paper.id), "hops": 3})
    assert response.status_code == 422


async def test_queue_overview_estimated_cost_null_without_usage_data(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.estimated_cost_usd is None
