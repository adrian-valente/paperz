"""Tests for the queue and exploration-run API (``paperz.api.queue``, T8b): auth, the overview
(running item, counts, next items including parked/failed, ETA, paused sources), the global
controls, ``PATCH /queue/items/{id}`` (bump/drop/retry with 404/409 mapping) and the
exploration-run list and controls. All against the per-worktree Postgres, rolled back per test.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    QueueItemState,
    SourceName,
)
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, QueueState
from paperz.schemas.queue import (
    ExplorationRunListResponse,
    ExplorationRunView,
    QueueItemView,
    QueueOverview,
)
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")


async def _paper(db: AsyncSession, title: str, **kwargs: object) -> Paper:
    paper = Paper(title=title, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def _item(db: AsyncSession, paper: Paper, **kwargs: object) -> QueueItem:
    item = QueueItem(paper_id=paper.id, **kwargs)
    db.add(item)
    await db.flush()
    return item


async def _run(db: AsyncSession, seed: Paper, **kwargs: object) -> ExplorationRun:
    run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, **kwargs)
    db.add(run)
    await db.flush()
    return run


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_queue_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/queue")).status_code == 401
    assert (await client.post("/api/v1/queue/pause", json={})).status_code == 401
    assert (await client.post("/api/v1/queue/resume")).status_code == 401
    assert (await client.patch(f"/api/v1/queue/items/{UNKNOWN}", json={})).status_code == 401
    assert (await client.get("/api/v1/exploration-runs")).status_code == 401
    assert (await client.post(f"/api/v1/exploration-runs/{UNKNOWN}/pause")).status_code == 401


# --------------------------------------------------------------------------- overview
# ---------------------------------------------------------------------------


async def test_overview_empty_queue(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.paused is False
    assert overview.concurrency == 1
    assert overview.running is None
    assert overview.counts.by_state == {}
    assert overview.counts.by_depth == {}
    assert overview.next_items == []
    assert overview.eta_seconds == 0.0
    assert overview.paused_sources == []


async def test_overview_shapes_running_counts_and_next_items(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed = await _paper(db, "Seed paper", is_seed=True, status=PaperStatus.READY)
    running_p = await _paper(db, "Running paper", status=PaperStatus.PDF_SEARCH)
    q1 = await _paper(db, "Queued one")
    author = Author(name="Alice")
    db.add(author)
    await db.flush()
    db.add(PaperAuthor(paper_id=q1.id, author_id=author.id, position=0))
    q2 = await _paper(db, "Queued two")
    parked_p = await _paper(db, "Parked paper", status=PaperStatus.NEEDS_PDF)
    failed_p = await _paper(db, "Failed paper", status=PaperStatus.FAILED)
    run = await _run(db, seed)
    await _item(
        db,
        running_p,
        state=QueueItemState.RUNNING,
        priority=40,
        depth=2,
        current_step=StepName.PDF_SEARCH,
        started_at=datetime.now(UTC),
        heartbeat_at=datetime.now(UTC),
        exploration_run_id=run.id,
    )
    await _item(
        db,
        q1,
        priority=40,
        depth=1,
        exploration_run_id=run.id,
        enqueued_at=datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC),
    )
    await _item(
        db,
        q2,
        priority=30,
        depth=2,
        exploration_run_id=run.id,
        enqueued_at=datetime(2026, 1, 1, 12, 0, 1, tzinfo=UTC),
    )
    await _item(db, parked_p, state=QueueItemState.PARKED, priority=40, depth=1)
    await _item(
        db,
        failed_p,
        state=QueueItemState.FAILED,
        priority=50,
        depth=1,
        attempts=3,
        last_error="boom",
        finished_at=datetime.now(UTC),
    )

    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.paused is False
    assert overview.running is not None
    assert overview.running.paper.title == "Running paper"
    assert overview.running.current_step == "pdf_search"
    assert overview.running.state is QueueItemState.RUNNING
    assert overview.running.position is None
    assert overview.counts.by_state == {
        QueueItemState.RUNNING: 1,
        QueueItemState.QUEUED: 2,
        QueueItemState.PARKED: 1,
        QueueItemState.FAILED: 1,
    }
    assert overview.counts.by_depth == {1: 2, 2: 2}  # non-terminal: q1+parked at 1, running+q2 at 2
    # claimable queued items first (claim order, 1-based positions), then parked, then failed
    assert [i.paper.title for i in overview.next_items] == [
        "Queued one",
        "Queued two",
        "Parked paper",
        "Failed paper",
    ]
    assert [i.position for i in overview.next_items] == [1, 2, None, None]
    assert [i.state for i in overview.next_items] == [
        QueueItemState.QUEUED,
        QueueItemState.QUEUED,
        QueueItemState.PARKED,
        QueueItemState.FAILED,
    ]
    assert overview.next_items[0].paper.authors[0].name == "Alice"
    assert overview.next_items[-1].last_error == "boom"
    # fallback ETA before any step timings exist: 3 s per no-PDF pending paper
    assert overview.eta_seconds is not None and overview.eta_seconds > 0


async def test_overview_lists_paused_sources_from_the_breaker_repo(
    api_app: FastAPI, client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    breaker = api_app.state.breaker
    await breaker.trip(SourceName.S2, datetime.now(UTC) + timedelta(minutes=10))
    try:
        overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
        paused = {p.source: p.until for p in overview.paused_sources}
        assert SourceName.S2 in paused and paused[SourceName.S2] is not None
    finally:
        await breaker.record_success(SourceName.S2)
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.paused_sources == []


# --------------------------------------------------------------------------- global controls
# ---------------------------------------------------------------------------


async def test_pause_and_resume(client: httpx.AsyncClient, authed: None, db: AsyncSession) -> None:
    overview = QueueOverview.model_validate(
        (await client.post("/api/v1/queue/pause", json={"reason": "S2 rate limit"})).json()
    )
    assert overview.paused is True
    assert overview.paused_reason == "S2 rate limit"
    qs = (await db.execute(select(QueueState))).scalar_one()
    assert (
        qs.paused is True and qs.paused_reason == "S2 rate limit" and qs.updated_by == TEST_USER.id
    )

    overview = QueueOverview.model_validate((await client.post("/api/v1/queue/resume")).json())
    assert overview.paused is False
    assert overview.paused_reason is None
    qs = (await db.execute(select(QueueState))).scalar_one()
    assert qs.paused is False and qs.paused_reason is None


# ---------------------------------------------------------------------------
# PATCH /queue/items/{id}
# ---------------------------------------------------------------------------


async def test_patch_bump_moves_item_to_the_top(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    p1 = await _paper(db, "a")
    p2 = await _paper(db, "b")
    i1 = await _item(db, p1, priority=10)
    await _item(db, p2, priority=50)
    response = await client.patch(f"/api/v1/queue/items/{i1.id}", json={"priority": 999})
    assert response.status_code == 200
    item = QueueItemView.model_validate(response.json())
    assert item.id == i1.id
    assert item.priority == 51  # above every open item (service.bump semantics)
    assert item.state is QueueItemState.QUEUED
    assert item.position == 1
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert [i.paper.title for i in overview.next_items] == ["a", "b"]


async def test_patch_drop_cancels_and_terminal_is_409(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "droppable")
    item = await _item(db, paper, priority=10)
    response = await client.patch(f"/api/v1/queue/items/{item.id}", json={"state": "cancelled"})
    assert response.status_code == 200
    dropped = QueueItemView.model_validate(response.json())
    assert dropped.state is QueueItemState.CANCELLED
    assert dropped.finished_at is not None
    assert dropped.position is None
    # dropping again: the item is terminal now
    response = await client.patch(f"/api/v1/queue/items/{item.id}", json={"state": "cancelled"})
    assert response.status_code == 409


async def test_patch_retry_requeues_failed_item(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "flaky", status=PaperStatus.FAILED)
    item = await _item(
        db, paper, state=QueueItemState.FAILED, priority=40, depth=1, attempts=3, last_error="boom"
    )
    response = await client.patch(f"/api/v1/queue/items/{item.id}", json={})
    assert response.status_code == 200
    retried = QueueItemView.model_validate(response.json())
    assert retried.state is QueueItemState.QUEUED
    assert retried.attempts == 0
    assert retried.last_error is None
    assert retried.position == 1

    # retry only works on failed items
    response = await client.patch(f"/api/v1/queue/items/{item.id}", json={})
    assert response.status_code == 409


async def test_patch_unknown_item_is_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    assert (
        await client.patch(f"/api/v1/queue/items/{UNKNOWN}", json={"priority": 1})
    ).status_code == 404
    assert (
        await client.patch(f"/api/v1/queue/items/{UNKNOWN}", json={"state": "cancelled"})
    ).status_code == 404
    assert (await client.patch(f"/api/v1/queue/items/{UNKNOWN}", json={})).status_code == 404


# --------------------------------------------------------------------------- exploration runs
# ---------------------------------------------------------------------------


async def test_exploration_runs_list(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed_a = await _paper(db, "Seed A", is_seed=True, doi="10.5555/a")
    seed_b = await _paper(db, "Seed B", is_seed=True, doi="10.5555/b")
    author = Author(name="Bob")
    db.add(author)
    await db.flush()
    db.add(PaperAuthor(paper_id=seed_a.id, author_id=author.id, position=0))
    # Run A still has an open item (the seed's) and one finished discovered paper. Its stored
    # counts are deliberately stale: the API must report live counts.
    run_a = await _run(
        db,
        seed_a,
        counts={"discovered": 12, "queued": 2, "ready": 8, "needs_pdf": 1, "failed": 1},
        started_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    await _item(db, seed_a, exploration_run_id=run_a.id, priority=100, depth=0)
    await _paper(
        db, "Found via A", doi="10.5555/a1", status=PaperStatus.READY, discovered_from=seed_a.id
    )
    # Run B has no open work left: listing it marks it done.
    run_b = await _run(db, seed_b, started_at=datetime(2026, 1, 3, tzinfo=UTC))
    await db.flush()

    body = ExplorationRunListResponse.model_validate(
        (await client.get("/api/v1/exploration-runs")).json()
    )
    assert len(body.items) == 2
    newest = body.items[0]  # newest first
    assert newest.seed_paper.id == seed_b.id
    assert newest.state is ExplorationRunState.DONE
    assert newest.max_depth == 2
    assert newest.counts.discovered == 1  # just the seed
    first = body.items[1]
    assert first.seed_paper.id == seed_a.id
    assert first.state is ExplorationRunState.ACTIVE
    assert first.seed_paper.authors[0].name == "Bob"
    assert (first.counts.discovered, first.counts.ready) == (2, 1)
    assert first.counts.failed == 0
    stored = (
        await db.execute(select(ExplorationRun.counts).where(ExplorationRun.id == run_a.id))
    ).scalar_one()
    assert stored["discovered"] == 2  # refreshed on read
    state_b = (
        await db.execute(select(ExplorationRun.state).where(ExplorationRun.id == run_b.id))
    ).scalar_one()
    assert state_b is ExplorationRunState.DONE

    page = ExplorationRunListResponse.model_validate(
        (await client.get("/api/v1/exploration-runs", params={"limit": 1})).json()
    )
    assert len(page.items) == 1 and page.next_cursor == "1"
    assert (await client.get("/api/v1/exploration-runs", params={"cursor": "x"})).status_code == 422


async def test_exploration_run_controls(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed = await _paper(db, "Seed", is_seed=True)
    run = await _run(db, seed)
    p_queued = await _paper(db, "queued item paper")
    p_parked = await _paper(db, "parked item paper", status=PaperStatus.NEEDS_PDF)
    await _item(db, p_queued, priority=40, exploration_run_id=run.id)
    await _item(db, p_parked, state=QueueItemState.PARKED, priority=40, exploration_run_id=run.id)

    paused = ExplorationRunView.model_validate(
        (await client.post(f"/api/v1/exploration-runs/{run.id}/pause")).json()
    )
    assert paused.state is ExplorationRunState.PAUSED
    assert paused.id == run.id
    # while paused, the run's queued item is not claimable -> not in the overview's next items
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert p_queued.id not in {i.paper.id for i in overview.next_items}

    resumed = ExplorationRunView.model_validate(
        (await client.post(f"/api/v1/exploration-runs/{run.id}/resume")).json()
    )
    assert resumed.state is ExplorationRunState.ACTIVE

    cancelled = ExplorationRunView.model_validate(
        (await client.post(f"/api/v1/exploration-runs/{run.id}/cancel")).json()
    )
    assert cancelled.state is ExplorationRunState.CANCELLED
    items = (
        (await db.execute(select(QueueItem).where(QueueItem.exploration_run_id == run.id)))
        .scalars()
        .all()
    )
    assert all(i.state is QueueItemState.CANCELLED for i in items)
    stored = (
        await db.execute(select(ExplorationRun).where(ExplorationRun.id == run.id))
    ).scalar_one()
    assert stored.state is ExplorationRunState.CANCELLED

    assert (await client.post(f"/api/v1/exploration-runs/{UNKNOWN}/pause")).status_code == 404
    assert (await client.post(f"/api/v1/exploration-runs/{UNKNOWN}/resume")).status_code == 404
    assert (await client.post(f"/api/v1/exploration-runs/{UNKNOWN}/cancel")).status_code == 404


async def test_queue_state_is_seeded_singleton(db: AsyncSession) -> None:
    """Sanity: migration 0002 seeded the singleton row the routes read."""
    await db.execute(text("SELECT 1"))  # keep the session warm
    qs = (await db.execute(select(QueueState))).scalar_one()
    assert qs.id is True and qs.paused is False and qs.concurrency == 1
