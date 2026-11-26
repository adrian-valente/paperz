"""Tests for the T8a queue and exploration-run stub routes: 2xx responses validate against
their response models; unknown ids are 404."""

from uuid import UUID

import httpx

from paperz.api.papers import EXPLORATION_RUN_ID, NEXT_ITEM_ID, RUNNING_ITEM_ID, SECOND_ITEM_ID
from paperz.contracts.domain import ExplorationRunState, QueueItemState
from paperz.schemas.queue import (
    ExplorationRunListResponse,
    ExplorationRunView,
    QueueItemView,
    QueueOverview,
)

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")


async def test_queue_overview_validates(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/queue")
    assert response.status_code == 200
    overview = QueueOverview.model_validate(response.json())
    assert overview.paused is False
    assert overview.concurrency == 1
    assert overview.running is not None
    assert overview.running.state is QueueItemState.RUNNING
    assert overview.running.current_step == "pdf_search"
    assert overview.running.started_at is not None
    assert overview.running.id == RUNNING_ITEM_ID
    assert overview.counts.by_state[QueueItemState.RUNNING] == 1
    assert overview.counts.by_state[QueueItemState.QUEUED] == 2
    assert overview.counts.by_depth == {1: 2, 2: 2}
    assert [item.id for item in overview.next_items] == [SECOND_ITEM_ID, NEXT_ITEM_ID]
    assert [item.position for item in overview.next_items] == [1, 2]
    assert overview.eta_seconds is not None and overview.eta_seconds > 0
    assert overview.paused_sources
    assert overview.paused_sources[0].until is not None


async def test_pause_and_resume(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/queue/pause", json={"reason": "S2 rate limit"})
    assert response.status_code == 200
    overview = QueueOverview.model_validate(response.json())
    assert overview.paused is True
    assert overview.paused_reason == "S2 rate limit"

    response = await client.post("/api/v1/queue/resume")
    assert response.status_code == 200
    overview = QueueOverview.model_validate(response.json())
    assert overview.paused is False
    assert overview.paused_reason is None


async def test_patch_item_bump_sets_priority(client: httpx.AsyncClient) -> None:
    response = await client.patch(f"/api/v1/queue/items/{SECOND_ITEM_ID}", json={"priority": 1000})
    assert response.status_code == 200
    item = QueueItemView.model_validate(response.json())
    assert item.id == SECOND_ITEM_ID
    assert item.priority == 1000
    assert item.state is QueueItemState.QUEUED


async def test_patch_item_drop_cancels(client: httpx.AsyncClient) -> None:
    response = await client.patch(
        f"/api/v1/queue/items/{NEXT_ITEM_ID}", json={"state": "cancelled"}
    )
    assert response.status_code == 200
    item = QueueItemView.model_validate(response.json())
    assert item.state is QueueItemState.CANCELLED
    assert item.finished_at is not None


async def test_patch_item_empty_body_retries(client: httpx.AsyncClient) -> None:
    response = await client.patch(f"/api/v1/queue/items/{RUNNING_ITEM_ID}", json={})
    assert response.status_code == 200
    item = QueueItemView.model_validate(response.json())
    assert item.state is QueueItemState.QUEUED
    assert item.attempts == 0
    assert item.last_error is None


async def test_patch_unknown_item_is_404(client: httpx.AsyncClient) -> None:
    response = await client.patch(f"/api/v1/queue/items/{UNKNOWN}", json={"priority": 1})
    assert response.status_code == 404


async def test_exploration_runs_list(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/exploration-runs")
    assert response.status_code == 200
    body = ExplorationRunListResponse.model_validate(response.json())
    assert len(body.items) == 1
    run = body.items[0]
    assert run.id == EXPLORATION_RUN_ID
    assert run.state is ExplorationRunState.ACTIVE
    assert run.max_depth == 2
    assert run.counts.discovered == 12
    assert run.seed_paper.is_seed is True


async def test_exploration_run_controls(client: httpx.AsyncClient) -> None:
    for action, expected in [
        ("pause", ExplorationRunState.PAUSED),
        ("resume", ExplorationRunState.ACTIVE),
        ("cancel", ExplorationRunState.CANCELLED),
    ]:
        response = await client.post(f"/api/v1/exploration-runs/{EXPLORATION_RUN_ID}/{action}")
        assert response.status_code == 200
        run = ExplorationRunView.model_validate(response.json())
        assert run.id == EXPLORATION_RUN_ID
        assert run.state is expected


async def test_exploration_run_unknown_id_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post(f"/api/v1/exploration-runs/{UNKNOWN}/pause")
    assert response.status_code == 404
