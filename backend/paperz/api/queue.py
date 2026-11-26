"""Queue and exploration-run API (design §6.7, §11). Owned by T8a/T8b.

T8a ships **stub routes** returning fixed, schema-valid example data (the running item is the
depth-2 example paper); nothing here touches the database. T8b replaces the handler bodies with
calls to the queue service functions of T6. Paths, models and status codes are the contract.
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status

from paperz.api.papers import (
    DEPTH2_PAPER_ID,
    EXPLORATION_RUN_ID,
    NEXT_ITEM_ID,
    NEXT_PAPER_ID,
    RUNNING_ITEM_ID,
    SECOND_ITEM_ID,
    SEED_PAPER_ID,
    STUB_PAPER_ID,
    STUB_T3,
    STUB_T4,
    example_paper,
    list_item_of,
)
from paperz.contracts.domain import (
    ExplorationRunState,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.schemas.papers import PaperListItem
from paperz.schemas.queue import (
    ExplorationRunCounts,
    ExplorationRunListResponse,
    ExplorationRunView,
    PausedSource,
    QueueCounts,
    QueueItemPatch,
    QueueItemView,
    QueueOverview,
    QueuePauseRequest,
)

router = APIRouter(tags=["queue"])


def _list_item(paper_id: UUID) -> PaperListItem:
    detail = example_paper(paper_id)
    assert detail is not None, f"stub data references unknown paper {paper_id}"
    return list_item_of(detail)


def example_items() -> list[QueueItemView]:
    """The stub queue: one running item and two queued items."""
    return [
        QueueItemView(
            id=RUNNING_ITEM_ID,
            paper=_list_item(DEPTH2_PAPER_ID),
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.RUNNING,
            priority=40,
            depth=2,
            current_step="pdf_search",
            attempts=1,
            last_error=None,
            position=None,
            exploration_run_id=EXPLORATION_RUN_ID,
            enqueued_by=None,
            enqueued_at=STUB_T3,
            started_at=STUB_T4,
            finished_at=None,
        ),
        QueueItemView(
            id=SECOND_ITEM_ID,
            paper=_list_item(STUB_PAPER_ID),
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.QUEUED,
            priority=40,
            depth=1,
            current_step=None,
            attempts=0,
            last_error=None,
            position=1,
            exploration_run_id=EXPLORATION_RUN_ID,
            enqueued_by=None,
            enqueued_at=STUB_T3,
            started_at=None,
            finished_at=None,
        ),
        QueueItemView(
            id=NEXT_ITEM_ID,
            paper=_list_item(NEXT_PAPER_ID),
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.QUEUED,
            priority=30,
            depth=2,
            current_step=None,
            attempts=0,
            last_error=None,
            position=2,
            exploration_run_id=EXPLORATION_RUN_ID,
            enqueued_by=None,
            enqueued_at=STUB_T4,
            started_at=None,
            finished_at=None,
        ),
    ]


def _example_overview(*, paused: bool = False, paused_reason: str | None = None) -> QueueOverview:
    items = example_items()
    running = next(item for item in items if item.state is QueueItemState.RUNNING)
    queued = [item for item in items if item.state is QueueItemState.QUEUED]
    return QueueOverview(
        paused=paused,
        paused_reason=paused_reason,
        concurrency=1,
        running=running,
        counts=QueueCounts(
            by_state={
                QueueItemState.QUEUED: 2,
                QueueItemState.RUNNING: 1,
                QueueItemState.DONE: 7,
                QueueItemState.PARKED: 1,
                QueueItemState.FAILED: 1,
                QueueItemState.CANCELLED: 0,
            },
            by_depth={1: 2, 2: 2},
        ),
        next_items=queued,
        eta_seconds=187.5,
        paused_sources=[
            PausedSource(
                source=SourceName.UNPAYWALL,
                until=datetime(2026, 11, 26, 13, 0, 0, tzinfo=UTC),
            )
        ],
    )


def _example_run(state: ExplorationRunState = ExplorationRunState.ACTIVE) -> ExplorationRunView:
    return ExplorationRunView(
        id=EXPLORATION_RUN_ID,
        seed_paper=_list_item(SEED_PAPER_ID),
        max_depth=2,
        state=state,
        started_at=STUB_T3,
        counts=ExplorationRunCounts(discovered=12, queued=2, ready=8, needs_pdf=1, failed=1),
    )


def _find_item(item_id: UUID) -> QueueItemView:
    for item in example_items():
        if item.id == item_id:
            return item
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="queue item not found")


# ---------------------------------------------------------------------------
# Stub routes (T8a).
# ---------------------------------------------------------------------------


@router.get("/queue", response_model=QueueOverview)
async def get_queue() -> QueueOverview:
    """STUB (T8a): a fixed overview. T8b calls the queue service's ``get_overview()`` (T6)."""
    return _example_overview()


@router.post("/queue/pause", response_model=QueueOverview)
async def pause_queue(body: QueuePauseRequest) -> QueueOverview:
    """STUB (T8a): returns the example overview in the paused state. T8b sets
    ``queue_state.paused``; the running item finishes its current step first."""
    return _example_overview(paused=True, paused_reason=body.reason)


@router.post("/queue/resume", response_model=QueueOverview)
async def resume_queue() -> QueueOverview:
    """STUB (T8a): returns the example overview resumed. T8b clears ``queue_state.paused``."""
    return _example_overview(paused=False)


@router.patch("/queue/items/{item_id}", response_model=QueueItemView)
async def patch_queue_item(item_id: UUID, body: QueueItemPatch) -> QueueItemView:
    """STUB (T8a): bump (``priority``), drop (``state: cancelled``) or retry (empty body)
    applied to the example item. T8b applies the change through the queue service (T6)."""
    item = _find_item(item_id)
    updates: dict[str, object] = {}
    if body.priority is not None:
        updates["priority"] = body.priority
    if body.state is not None:
        updates["state"] = QueueItemState(body.state)
        updates["position"] = None
        updates["finished_at"] = STUB_T4
    if not updates:
        # Retry: re-enqueue a failed item at its original priority.
        updates = {
            "state": QueueItemState.QUEUED,
            "attempts": 0,
            "last_error": None,
            "position": 1,
            "started_at": None,
            "finished_at": None,
        }
    return item.model_copy(update=updates)


@router.get("/exploration-runs", response_model=ExplorationRunListResponse)
async def list_exploration_runs(
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ExplorationRunListResponse:
    """STUB (T8a): the seed's example run. T8b lists ``exploration_runs`` rows."""
    runs = [_example_run()]
    try:
        offset = int(cursor) if cursor is not None else 0
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    page = runs[offset : offset + limit]
    next_cursor = str(offset + limit) if offset + limit < len(runs) else None
    return ExplorationRunListResponse(items=page, next_cursor=next_cursor)


def _run_or_404(run_id: UUID) -> ExplorationRunView:
    if run_id != EXPLORATION_RUN_ID:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="exploration run not found"
        )
    return _example_run()


@router.post("/exploration-runs/{run_id}/pause", response_model=ExplorationRunView)
async def pause_exploration_run(run_id: UUID) -> ExplorationRunView:
    """STUB (T8a): the example run paused. T8b sets the run's state; queued items of the run are
    skipped while paused."""
    _run_or_404(run_id)
    return _example_run(ExplorationRunState.PAUSED)


@router.post("/exploration-runs/{run_id}/resume", response_model=ExplorationRunView)
async def resume_exploration_run(run_id: UUID) -> ExplorationRunView:
    """STUB (T8a): the example run resumed. T8b clears the paused state."""
    _run_or_404(run_id)
    return _example_run(ExplorationRunState.ACTIVE)


@router.post("/exploration-runs/{run_id}/cancel", response_model=ExplorationRunView)
async def cancel_exploration_run(run_id: UUID) -> ExplorationRunView:
    """STUB (T8a): the example run cancelled. T8b cancels the run and drops its queued items."""
    _run_or_404(run_id)
    return _example_run(ExplorationRunState.CANCELLED)
