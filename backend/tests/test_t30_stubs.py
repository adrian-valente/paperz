"""T30 (sprint 3): contract-level tests for the stub routes — every new route exists, requires
auth (``CurrentUser``), the admin ones reject members (``AdminUser`` 403), and that none of them
is a 501 stub any more: the label routes and the ``GET /papers`` label/pool/type filters are
implemented by T33 (see ``test_t33_api.py``), the review routes by T34 (see ``test_t34_api.py``).
Same fixtures as ``test_api_s2_contract_stubs.py`` (the app's
lifespan needs the per-worktree Postgres).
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
from paperz.contracts.domain import PaperStatus, UserRole
from paperz.models.papers import Paper
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

POOL_ID = UUID("10000000-0000-4000-8000-000000000001")
LABEL_ID = UUID("20000000-0000-4000-8000-000000000002")
PAPER_ID = UUID("30000000-0000-4000-8000-000000000003")
REVISION_ID = UUID("40000000-0000-4000-8000-000000000004")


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


#: Every T30 route: (method, path, json body). Bodies are schema-valid minimal requests.
LABEL_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("get", "/api/v1/label-pools", None),
    ("post", "/api/v1/label-pools", {"name": "Topics"}),
    ("patch", f"/api/v1/label-pools/{POOL_ID}", {"description": "d"}),
    ("post", f"/api/v1/label-pools/{POOL_ID}/archive", None),
    ("post", f"/api/v1/label-pools/{POOL_ID}/label-papers", {"estimate_only": True}),
    ("get", f"/api/v1/label-pools/{POOL_ID}/labels", None),
    ("get", "/api/v1/labels/recent", None),
    ("post", "/api/v1/labels", {"pool_id": str(POOL_ID), "name": "diffusion"}),
    ("get", f"/api/v1/labels/{LABEL_ID}", None),
    ("patch", f"/api/v1/labels/{LABEL_ID}", {"name": "renamed"}),
    ("post", f"/api/v1/labels/{LABEL_ID}/merge", {"into": str(POOL_ID)}),
    ("post", f"/api/v1/papers/{PAPER_ID}/labels", {"label_id": str(LABEL_ID)}),
    ("delete", f"/api/v1/papers/{PAPER_ID}/labels/{LABEL_ID}", None),
]

REVIEW_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("get", f"/api/v1/labels/{LABEL_ID}/review", None),
    ("put", f"/api/v1/labels/{LABEL_ID}/review", {"content_md": "# Edit"}),
    ("get", f"/api/v1/labels/{LABEL_ID}/review/revisions", None),
    ("get", f"/api/v1/labels/{LABEL_ID}/review/revisions/{REVISION_ID}", None),
    ("post", f"/api/v1/labels/{LABEL_ID}/review/revisions/{REVISION_ID}/restore", None),
    ("post", f"/api/v1/labels/{LABEL_ID}/review/rebuild", {"mode": "full", "estimate_only": True}),
    ("get", "/api/v1/reviews/status", None),
    ("put", "/api/v1/reviews/schedule", {"enabled": True, "hour": 3, "timezone": "UTC"}),
]

#: The admin-only T30 routes (pools create/update/archive, the review schedule update). The
#: schedule update is implemented by T34, so it is only in the 403 test, not the 501 one.
ADMIN_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("post", "/api/v1/label-pools", {"name": "Topics"}),
    ("patch", f"/api/v1/label-pools/{POOL_ID}", {"description": "d"}),
    ("post", f"/api/v1/label-pools/{POOL_ID}/archive", None),
    ("put", "/api/v1/reviews/schedule", {"enabled": True, "hour": 3, "timezone": "UTC"}),
]

#: The pool admin routes (implemented by T33; the schedule update by T34 is checked separately).
POOL_ADMIN_ROUTES: list[tuple[str, str, dict[str, object] | None]] = [
    ("post", "/api/v1/label-pools", {"name": "Topics"}),
    ("patch", f"/api/v1/label-pools/{POOL_ID}", {"description": "d"}),
    ("post", f"/api/v1/label-pools/{POOL_ID}/archive", None),
]

ALL_ROUTES = LABEL_ROUTES + REVIEW_ROUTES


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_t30_routes_require_auth(client: httpx.AsyncClient) -> None:
    for method, path, body in ALL_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 401, f"{method.upper()} {path}: {response.status_code}"


async def test_t30_admin_routes_reject_members(client: httpx.AsyncClient, member: None) -> None:
    for method, path, body in ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, f"{method.upper()} {path}: {response.status_code}"


async def test_t30_admin_routes_accept_admin(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    # The pool routes are implemented by T33: no 501 (the random ids answer 404, a create 200).
    # The ``db`` fixture wraps the session in a savepoint, so the create is rolled back.
    for method, path, body in POOL_ADMIN_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code != 501, (
            f"{method.upper()} {path}: {response.status_code} {response.text}"
        )
    # The review schedule update is implemented by T34.
    response = await client.put(
        "/api/v1/reviews/schedule", json={"enabled": True, "hour": 3, "timezone": "UTC"}
    )
    assert response.status_code == 200


# --------------------------------------------------------------------------- stubs answer 501
# ---------------------------------------------------------------------------


async def test_t30_review_routes_are_implemented_by_t34(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The review routes no longer answer 501: T34 implemented them (asserted in
    ``test_t34_api.py``). Here we only check they are not stubs anymore: an unknown label gives
    404 (not 501), and the status route answers 200."""
    skip = {"/api/v1/reviews/status", "/api/v1/reviews/schedule"}  # checked below
    for method, path, body in REVIEW_ROUTES:
        if path in skip:
            continue
        response = await client.request(method, path, json=body)
        assert response.status_code != 501, f"{method.upper()} {path}: {response.status_code}"
        assert response.status_code == 404, f"{method.upper()} {path}: {response.status_code}"
    assert (await client.get("/api/v1/reviews/status")).status_code == 200
    assert (
        await client.put(
            "/api/v1/reviews/schedule", json={"enabled": True, "hour": 3, "timezone": "UTC"}
        )
    ).status_code == 200


async def test_t30_label_routes_are_implemented(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """T33 implemented the label routes: they no longer answer 501 (unknown ids answer 404).
    The ``db`` fixture rolls the writes back."""
    for method, path, body in LABEL_ROUTES:
        response = await client.request(method, path, json=body)
        assert response.status_code != 501, f"{method.upper()} {path}: {response.status_code}"


async def test_t30_stubs_reject_invalid_bodies_with_422(
    client: httpx.AsyncClient, authed: None
) -> None:
    """The request models are enforced before the 501: the contract validates."""
    assert (await client.post("/api/v1/label-pools", json={"name": ""})).status_code == 422
    assert (await client.post("/api/v1/labels", json={"pool_id": str(POOL_ID)})).status_code == 422
    assert (await client.post(f"/api/v1/papers/{PAPER_ID}/labels", json={})).status_code == 422
    assert (
        await client.put(f"/api/v1/labels/{LABEL_ID}/review", json={"content_md": ""})
    ).status_code == 422
    assert (
        await client.post(f"/api/v1/labels/{LABEL_ID}/review/rebuild", json={"mode": "sideways"})
    ).status_code == 422
    assert (
        await client.put("/api/v1/reviews/schedule", json={"timezone": "Mars/Olympus_Mons"})
    ).status_code == 422


async def test_t30_stub_paths_reject_malformed_ids(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get("/api/v1/labels/not-a-uuid")
    assert response.status_code == 422
    response = await client.get("/api/v1/labels/recent", params={"limit": 0})
    assert response.status_code == 422


# --------------------------------------------------------------------------- GET /papers filters
# ---------------------------------------------------------------------------


async def test_papers_list_without_the_s3_filters_still_works(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    db.add(Paper(title="A paper", status=PaperStatus.READY))
    await db.flush()
    response = await client.get("/api/v1/papers")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1
    # the additive label chips default to empty until T33 fills them
    assert response.json()["items"][0]["labels"] == []


async def test_papers_list_s3_filters_work_now(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """T33 implemented the label/pool/type filters: they filter server-side; unknown ids match
    nothing (200 with an empty page, no 501)."""
    db.add(Paper(title="A paper", status=PaperStatus.READY))
    await db.flush()
    for params in (
        {"label_id": str(LABEL_ID)},
        {"pool_id": str(POOL_ID)},
        {"type": "method"},
        {"label_id": str(LABEL_ID), "q": "diffusion"},
    ):
        response = await client.get("/api/v1/papers", params=params)
        assert response.status_code == 200, f"{params}: {response.status_code}"
        assert response.json()["items"] == []


async def test_papers_list_reprocess_substeps_validation(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.post(
        f"/api/v1/papers/{PAPER_ID}/reprocess", json={"substeps": ["nope"]}
    )
    assert response.status_code == 422
    # a valid substeps list passes validation and reaches the (implemented) reprocess route,
    # which 404s on the unknown paper
    response = await client.post(
        f"/api/v1/papers/{PAPER_ID}/reprocess", json={"steps": ["analyze"], "substeps": ["label"]}
    )
    assert response.status_code == 404
