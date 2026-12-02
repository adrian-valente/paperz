"""R2 tests: the review API is opt-in — no schedule route, and the create-page flow is
estimate-then-build (design §6.8 as changed by R2).

- ``PUT /api/v1/reviews/schedule`` is gone (404, also when authenticated/admin);
- ``GET /api/v1/reviews/status`` keeps last run + cost + pending labels, without schedule fields;
- a label without a page reports ``has_page = false``; the create flow is
  ``POST .../rebuild {estimate_only: true}`` (estimate) then ``{estimate_only: false}`` (run row +
  deferred job), and the build lands only via the worker's manual job.
"""

from collections.abc import Iterator
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.api.reviews import get_review_deferrer, get_review_prompts
from paperz.contracts.labels import ReviewBuildMode, ReviewTrigger
from paperz.models.labels import Label
from paperz.models.reviews import ReviewBuildRun, ReviewPage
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
        paper = await make_paper(db, f"r2-p{i}", title=f"Paper {i}")
        await make_summary(db, paper)
        await add_paper_label(db, paper, label, at=FROZEN_NOW)
    return label


async def test_put_review_schedule_route_is_gone(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.put(
        "/api/v1/reviews/schedule", json={"enabled": True, "hour": 3, "timezone": "UTC"}
    )
    assert response.status_code == 404
    # an invalid body does not matter anymore — the route does not exist
    assert (
        await client.put("/api/v1/reviews/schedule", json={"timezone": "Mars/Olympus_Mons"})
    ).status_code == 404


async def test_create_page_flow_estimate_then_build(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    fake_deferrer: FakeDeferrer,
) -> None:
    """R2 create-page flow: the label has no page (``has_page = false``); the estimate comes
    first, then the build is deferred as a manual job; only the worker's job writes the page."""
    label = await _label_with_papers(db, 2)

    page = (await client.get(f"/api/v1/labels/{label.id}/review")).json()
    assert page["has_page"] is False
    assert page["content_md"] == ""
    assert page["pending_papers"] == 2

    # 1. the estimate (what the confirm dialog shows before anything starts)
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/rebuild",
        json={"mode": "full", "estimate_only": True},
    )
    assert response.status_code == 200
    estimate = response.json()
    assert estimate["estimate_only"] is True
    assert estimate["mode"] == "full"
    assert estimate["papers"] == 2
    assert estimate["estimated_calls"] == 2  # one cluster of <= 20 papers + composition
    assert estimate["estimated_cost_usd"] > 0
    assert estimate["run_id"] is None
    assert fake_deferrer.calls == []
    assert (await db.execute(select(ReviewBuildRun))).all() == []

    # 2. the build: run row + deferred job, still no page (the worker runs the job later; the
    #    engine-level create-page build is covered by test_r2_engine.py)
    response = await client.post(
        f"/api/v1/labels/{label.id}/review/rebuild",
        json={"mode": "full", "estimate_only": False},
    )
    assert response.status_code == 200
    started = response.json()
    assert started["estimate_only"] is False and started["run_id"] is not None
    assert fake_deferrer.calls == [(UUID(started["run_id"]), label.id, ReviewBuildMode.FULL)]
    run = (await db.execute(select(ReviewBuildRun))).scalars().one()
    assert run.trigger == ReviewTrigger.MANUAL
    assert await db.get(ReviewPage, label.id) is None  # nothing built yet
    page = (await client.get(f"/api/v1/labels/{label.id}/review")).json()
    assert page["has_page"] is False

    # 3. once the build lands (the page row gets content), has_page flips to true
    db.add(ReviewPage(label_id=label.id, content_md="# Built page", last_built_at=FROZEN_NOW))
    await db.flush()
    page = (await client.get(f"/api/v1/labels/{label.id}/review")).json()
    assert page["has_page"] is True
    assert page["content_md"] == "# Built page"
    assert page["last_built_at"] is not None
