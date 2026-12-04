"""T48: the PDF re-search API routes in :mod:`paperz.api.papers` (sprint 4): auth (any user for one
paper, admin for all), the estimate, the enqueue at the lowest priority, and the skips (papers
already queued/running; idempotence). Plus ``PaperListItem.pdf_searched_at`` on the list.

Same fixtures as the other API tests (``test_api_support``): the route commits stay inside the
rolled-back transaction.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, QueueItemState, UserRole
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.users import User
from paperz.pipeline.pdf_research import PDF_RESEARCH_PRIORITY, SKIP_ALREADY_QUEUED
from tests.test_api_s2_support import make_paper
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

MEMBER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="member@example.com",
    name="Meg Member",
    role=UserRole.MEMBER,
    via="token",
)


@pytest.fixture
def member(api_app: FastAPI, db: AsyncSession) -> Iterator[None]:
    api_app.dependency_overrides[current_user] = lambda: MEMBER
    db.add(
        User(
            id=MEMBER.id,
            email=MEMBER.email,
            password_hash="not-a-real-hash",
            name=MEMBER.name,
            role=MEMBER.role,
        )
    )
    yield
    api_app.dependency_overrides.pop(current_user, None)


async def _needs_pdf(
    db: AsyncSession,
    title: str,
    *,
    state: QueueItemState | None = QueueItemState.PARKED,
    searched_days_ago: int | None = None,
) -> Paper:
    paper = await make_paper(
        db,
        title=title,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        pdf_searched_at=(
            None
            if searched_days_ago is None
            else datetime.now(UTC) - timedelta(days=searched_days_ago)
        ),
    )
    if state is not None:
        db.add(
            QueueItem(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=40,
                depth=paper.min_depth,
                state=state,
            )
        )
    await db.flush()
    return paper


async def _items(db: AsyncSession, paper_id: uuid.UUID) -> list[QueueItem]:
    return list(
        (await db.execute(select(QueueItem).where(QueueItem.paper_id == paper_id))).scalars().all()
    )


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_t48_pdf_research_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/v1/papers/pdf-research", json={})).status_code == 401
    assert (await client.post(f"/api/v1/papers/{uuid.uuid4()}/pdf-research")).status_code == 401


async def test_t48_pdf_research_all_requires_admin(
    client: httpx.AsyncClient, member: None, db: AsyncSession
) -> None:
    await _needs_pdf(db, "a")
    response = await client.post("/api/v1/papers/pdf-research", json={"estimate_only": True})
    assert response.status_code == 403
    response = await client.post("/api/v1/papers/pdf-research", json={"estimate_only": False})
    assert response.status_code == 403


# --------------------------------------------------------------------------- one paper (any user)
# ---------------------------------------------------------------------------


async def test_t48_pdf_research_one_enqueues_at_the_lowest_priority(
    client: httpx.AsyncClient, member: None, db: AsyncSession
) -> None:
    paper = await _needs_pdf(db, "parked", searched_days_ago=12)
    response = await client.post(f"/api/v1/papers/{paper.id}/pdf-research")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {"paper_id": str(paper.id), "enqueued": True, "skipped": None}
    items = await _items(db, paper.id)
    assert len(items) == 1
    item = items[0]
    assert item.state == QueueItemState.QUEUED  # the parked item was reactivated
    assert item.priority == PDF_RESEARCH_PRIORITY
    assert item.start_step == StepName.PDF_SEARCH
    assert item.steps is None
    assert item.enqueued_by == MEMBER.id
    row = (await db.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.last_completed_step is None


async def test_t48_pdf_research_one_is_idempotent_and_skips_open_items(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _needs_pdf(db, "parked")
    first = await client.post(f"/api/v1/papers/{paper.id}/pdf-research")
    assert first.status_code == 200 and first.json()["enqueued"] is True
    second = await client.post(f"/api/v1/papers/{paper.id}/pdf-research")
    assert second.status_code == 200
    assert second.json()["enqueued"] is False
    assert second.json()["skipped"] == SKIP_ALREADY_QUEUED
    assert len(await _items(db, paper.id)) == 1  # no duplicate item

    running = await _needs_pdf(db, "running", state=QueueItemState.RUNNING)
    response = await client.post(f"/api/v1/papers/{running.id}/pdf-research")
    assert response.status_code == 200
    assert response.json()["enqueued"] is False
    assert response.json()["skipped"] == SKIP_ALREADY_QUEUED


async def test_t48_pdf_research_one_404_and_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.post(f"/api/v1/papers/{uuid.uuid4()}/pdf-research")
    assert response.status_code == 404
    ready = await make_paper(db, "ready", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND)
    response = await client.post(f"/api/v1/papers/{ready.id}/pdf-research")
    assert response.status_code == 409


# ------------------------------------------------------------------ all needs_pdf papers (admin)
# ------------------------------------------------------------------


async def test_t48_pdf_research_all_estimate_then_enqueue(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    a = await _needs_pdf(db, "a")
    b = await _needs_pdf(db, "b")
    queued = await _needs_pdf(db, "queued", state=QueueItemState.QUEUED)
    running = await _needs_pdf(db, "running", state=QueueItemState.RUNNING)
    ready = await make_paper(db, "ready", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND)

    # Estimate (default body: estimate_only=true) — counts only, enqueues nothing.
    response = await client.post("/api/v1/papers/pdf-research", json={})
    assert response.status_code == 200, response.text
    assert response.json() == {"estimate_only": True, "papers": 2, "enqueued": None}
    for paper in (a, b):
        assert (await _items(db, paper.id))[0].state == QueueItemState.PARKED

    # Enqueue.
    response = await client.post("/api/v1/papers/pdf-research", json={"estimate_only": False})
    assert response.status_code == 200, response.text
    assert response.json() == {"estimate_only": False, "papers": 2, "enqueued": 2}
    for paper in (a, b):
        item = (await _items(db, paper.id))[0]
        assert item.state == QueueItemState.QUEUED
        assert item.priority == PDF_RESEARCH_PRIORITY
        assert item.start_step == StepName.PDF_SEARCH
    # The already queued/running ones were skipped, and the ready paper is not in scope.
    assert (await _items(db, queued.id))[0].state == QueueItemState.QUEUED
    assert (await _items(db, running.id))[0].state == QueueItemState.RUNNING
    assert await _items(db, ready.id) == []


async def test_t48_papers_list_carries_pdf_searched_at(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    searched = await _needs_pdf(db, "searched", searched_days_ago=5)
    never = await _needs_pdf(db, "never", searched_days_ago=None)
    await db.flush()
    response = await client.get("/api/v1/papers", params={"status": "needs_pdf"})
    assert response.status_code == 200, response.text
    by_id = {item["id"]: item for item in response.json()["items"]}
    assert by_id[str(searched.id)]["pdf_searched_at"] is not None
    assert by_id[str(never.id)]["pdf_searched_at"] is None
