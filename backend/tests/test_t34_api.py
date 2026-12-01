"""T34 tests: the review API routes in :mod:`paperz.api.reviews` (design §11; planning sprint 3
T34) — page get/save with the overwrite flag, revisions (list/get/restore), rebuild estimate and
defer, status and schedule. Same fixtures as the other API tests (``test_api_support``); the
prompt repo and the maintenance-queue deferrer are overridden with fakes.
"""

from collections.abc import Iterator
from datetime import datetime
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.api.reviews import get_review_deferrer, get_review_prompts
from paperz.contracts.labels import ReviewAuthor, ReviewBuildMode, ReviewSchedule, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.reviews import ReviewBuildRun, ReviewPageRevision
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_t34_support import (
    FROZEN_NOW,
    FakeDeferrer,
    add_paper_label,
    make_label,
    make_paper,
    make_pool,
    make_summary,
    review_prompts,
)

pytestmark = pytest.mark.db


@pytest.fixture
def fake_deferrer(api_app: FastAPI) -> Iterator[FakeDeferrer]:
    deferrer = FakeDeferrer()
    api_app.dependency_overrides[get_review_deferrer] = lambda: deferrer
    api_app.dependency_overrides[get_review_prompts] = lambda: review_prompts()
    yield deferrer
    api_app.dependency_overrides.pop(get_review_deferrer, None)
    api_app.dependency_overrides.pop(get_review_prompts, None)


async def _label_with_papers(db: AsyncSession, n: int = 2) -> Label:
    pool = await make_pool(db)
    label = await make_label(db, pool, "diffusion", description="Diffusion models")
    for i in range(1, n + 1):
        paper = await make_paper(db, f"api-p{i}", title=f"Paper {i}")
        await make_summary(db, paper)
        await add_paper_label(db, paper, label, at=FROZEN_NOW)
    return label


# --------------------------------------------------------------------------- the page


async def test_get_review_page_unknown_label_404(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.get(f"/api/v1/labels/{UUID(int=1)}/review")
    assert response.status_code == 404


async def test_get_review_page_without_page_is_empty_with_pending_count(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    label = await _label_with_papers(db, 3)
    response = await client.get(f"/api/v1/labels/{label.id}/review")
    assert response.status_code == 200
    body = response.json()
    assert body["label_id"] == str(label.id)
    assert body["content_md"] == ""
    assert body["pending_papers"] == 3
    assert body["built_through"] is None
    assert body["needs_full_rebuild"] is False


async def test_put_review_page_saves_and_reports_overwrite(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    label = await _label_with_papers(db, 1)
    response = await client.put(f"/api/v1/labels/{label.id}/review", json={"content_md": "# First"})
    assert response.status_code == 200
    body = response.json()
    assert body["page"]["content_md"] == "# First"
    assert body["page"]["updated_by"] == "user"
    assert body["revision"]["trigger"] == "edit"
    assert body["revision"]["author"] == "user"
    assert body["revision"]["content_md"] == "# First"
    assert body["overwrote_newer"] is False
    first_updated_at = body["page"]["updated_at"]

    # a second save based on a stale updated_at still wins but reports overwrote_newer
    response = await client.put(
        f"/api/v1/labels/{label.id}/review",
        json={"content_md": "# Second", "base_updated_at": "2000-01-01T00:00:00Z"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["page"]["content_md"] == "# Second"  # last write wins
    assert body["overwrote_newer"] is True
    assert body["page"]["updated_at"] > first_updated_at

    # a save based on the current updated_at does not report an overwrite
    response = await client.put(
        f"/api/v1/labels/{label.id}/review",
        json={"content_md": "# Third", "base_updated_at": body["page"]["updated_at"]},
    )
    assert response.json()["overwrote_newer"] is False

    rows = (
        (await db.execute(select(ReviewPageRevision).order_by(ReviewPageRevision.created_at)))
        .scalars()
        .all()
    )
    assert [r.content_md for r in rows] == ["# First", "# Second", "# Third"]
    assert all(r.trigger == ReviewTrigger.EDIT and r.author == ReviewAuthor.USER for r in rows)


async def test_put_review_page_unknown_label_404(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.put(f"/api/v1/labels/{UUID(int=2)}/review", json={"content_md": "# x"})
    assert response.status_code == 404


# --------------------------------------------------------------------------- revisions


async def test_revisions_list_get_and_restore(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    label = await _label_with_papers(db, 1)
    await client.put(f"/api/v1/labels/{label.id}/review", json={"content_md": "# v1"})
    second = await client.put(f"/api/v1/labels/{label.id}/review", json={"content_md": "# v2"})
    second_body = second.json()

    response = await client.get(f"/api/v1/labels/{label.id}/review/revisions", params={"limit": 1})
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 1
    assert "content_md" not in body["items"][0]  # summaries only
    assert body["items"][0]["id"] == second_body["revision"]["id"]
    assert body["next_cursor"] is not None

    page2 = await client.get(
        f"/api/v1/labels/{label.id}/review/revisions",
        params={"limit": 1, "cursor": body["next_cursor"]},
    )
    assert page2.status_code == 200
    assert len(page2.json()["items"]) == 1
    assert page2.json()["items"][0]["id"] != body["items"][0]["id"]
    assert page2.json()["next_cursor"] is None

    # malformed cursor -> 422
    response = await client.get(
        f"/api/v1/labels/{label.id}/review/revisions", params={"cursor": "garbage"}
    )
    assert response.status_code == 422

    # one revision with content
    revision_id = body["items"][0]["id"]
    response = await client.get(f"/api/v1/labels/{label.id}/review/revisions/{revision_id}")
    assert response.status_code == 200
    assert response.json()["content_md"] == "# v2"

    # restore the older revision
    older_id = page2.json()["items"][0]["id"]
    response = await client.post(f"/api/v1/labels/{label.id}/review/revisions/{older_id}/restore")
    assert response.status_code == 200
    body = response.json()
    assert body["page"]["content_md"] == "# v1"
    assert body["revision"]["trigger"] == "restore"
    assert body["revision"]["author"] == "user"
    assert body["overwrote_newer"] is False
    # the restore is itself a revision (undoable)
    rows = (await db.execute(select(ReviewPageRevision))).scalars().all()
    assert [r.trigger for r in rows] == [
        ReviewTrigger.EDIT,
        ReviewTrigger.EDIT,
        ReviewTrigger.RESTORE,
    ]

    # unknown revision -> 404
    response = await client.get(f"/api/v1/labels/{label.id}/review/revisions/{UUID(int=99)}")
    assert response.status_code == 404
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/revisions/{UUID(int=99)}/restore"
    )
    assert response.status_code == 404


async def test_revisions_unknown_label_404(client: httpx.AsyncClient, authed: None) -> None:
    label_id = UUID(int=3)
    assert (await client.get(f"/api/v1/labels/{label_id}/review/revisions")).status_code == 404


# --------------------------------------------------------------------------- rebuilds


async def test_rebuild_estimate_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, fake_deferrer: FakeDeferrer
) -> None:
    label = await _label_with_papers(db, 3)
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/rebuild",
        json={"mode": "incremental", "estimate_only": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["estimate_only"] is True
    assert body["mode"] == "incremental"
    assert body["papers"] == 3
    assert body["estimated_calls"] == 1
    assert body["estimated_cost_usd"] > 0
    assert "rendered" in body["basis"]
    assert body["run_id"] is None
    assert fake_deferrer.calls == []  # nothing deferred
    assert (await db.execute(select(ReviewBuildRun))).all() == []


async def test_rebuild_full_estimate_counts_clusters(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, fake_deferrer: FakeDeferrer
) -> None:
    label = await _label_with_papers(db, 21)
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/rebuild",
        json={"mode": "full", "estimate_only": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "full"
    assert body["papers"] == 21
    assert body["estimated_calls"] == 3  # 2 clusters (20+1) + 1 rebuild


async def test_rebuild_defers_a_job_and_returns_the_run_id(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, fake_deferrer: FakeDeferrer
) -> None:
    label = await _label_with_papers(db, 2)
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/rebuild",
        json={"mode": "full", "estimate_only": False},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["estimate_only"] is False
    assert body["mode"] == "full"
    assert body["run_id"] is not None
    assert fake_deferrer.calls == [(UUID(body["run_id"]), label.id, ReviewBuildMode.FULL)]
    runs = (await db.execute(select(ReviewBuildRun))).scalars().all()
    assert len(runs) == 1 and str(runs[0].id) == body["run_id"]
    assert runs[0].trigger == ReviewTrigger.MANUAL


async def test_rebuild_unknown_label_404(
    client: httpx.AsyncClient, authed: None, fake_deferrer: FakeDeferrer
) -> None:
    for estimate_only in (True, False):
        response = await client.post(
            f"/api/v1/labels/{UUID(int=4)}/review/rebuild",
            json={"mode": "incremental", "estimate_only": estimate_only},
        )
        assert response.status_code == 404


# --------------------------------------------------------------------------- status and schedule


async def test_review_status_defaults(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _label_with_papers(db, 2)
    response = await client.get("/api/v1/reviews/status")
    assert response.status_code == 200
    body = response.json()
    assert body["schedule"] == ReviewSchedule().model_dump(mode="json")
    assert body["labels_pending"] == 1
    assert body["last_run"] is None
    assert body["last_run_cost_usd"] is None
    # enabled by default -> a next run exists, computed in Europe/Paris
    assert body["next_run_at"] is not None
    next_run = datetime.fromisoformat(body["next_run_at"].replace("Z", "+00:00"))
    assert next_run.tzinfo is not None


async def test_review_status_shows_the_last_run_with_cost(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    from decimal import Decimal

    await _label_with_papers(db, 1)
    db.add(
        ReviewBuildRun(
            trigger=ReviewTrigger.NIGHTLY,
            started_at=FROZEN_NOW,
            finished_at=FROZEN_NOW,
            labels_built=1,
            labels_failed=0,
            cost_usd=Decimal("0.0042"),
        )
    )
    await db.flush()
    response = await client.get("/api/v1/reviews/status")
    body = response.json()
    assert body["last_run"]["trigger"] == "nightly"
    assert body["last_run"]["labels_built"] == 1
    assert body["last_run_cost_usd"] == 0.0042
    assert body["labels_pending"] == 1


async def test_put_review_schedule_admin_only_and_effective(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.put(
        "/api/v1/reviews/schedule",
        json={"enabled": True, "hour": 22, "timezone": "America/New_York"},
    )
    assert response.status_code == 200
    assert response.json() == {"enabled": True, "hour": 22, "timezone": "America/New_York"}
    status = (await client.get("/api/v1/reviews/status")).json()
    assert status["schedule"] == {"enabled": True, "hour": 22, "timezone": "America/New_York"}

    # unknown timezone -> 422 (validated by ReviewSchedule)
    response = await client.put(
        "/api/v1/reviews/schedule", json={"enabled": True, "hour": 3, "timezone": "Nope/Nope"}
    )
    assert response.status_code == 422


async def test_put_review_schedule_rejects_members(
    client: httpx.AsyncClient, db: AsyncSession, api_app: FastAPI
) -> None:
    import uuid

    from paperz.auth.deps import current_user
    from paperz.contracts.auth import AuthenticatedUser
    from paperz.contracts.domain import UserRole

    member = AuthenticatedUser(
        id=uuid.uuid4(), email="m@example.com", name="Member", role=UserRole.MEMBER, via="token"
    )
    api_app.dependency_overrides[current_user] = lambda: member
    try:
        response = await client.put(
            "/api/v1/reviews/schedule", json={"enabled": True, "hour": 3, "timezone": "UTC"}
        )
        assert response.status_code == 403
    finally:
        api_app.dependency_overrides.pop(current_user, None)


async def test_review_routes_require_auth(client: httpx.AsyncClient) -> None:
    label_id = UUID(int=5)
    assert (await client.get(f"/api/v1/labels/{label_id}/review")).status_code == 401
    assert (
        await client.put(f"/api/v1/labels/{label_id}/review", json={"content_md": "x"})
    ).status_code == 401
    assert (await client.get(f"/api/v1/labels/{label_id}/review/revisions")).status_code == 401
    assert (
        await client.post(f"/api/v1/labels/{label_id}/review/rebuild", json={})
    ).status_code == 401
    assert (await client.get("/api/v1/reviews/status")).status_code == 401
    assert (await client.put("/api/v1/reviews/schedule", json={})).status_code == 401
