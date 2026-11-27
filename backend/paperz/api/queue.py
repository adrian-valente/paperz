"""Queue and exploration-run API (design §6.7, §11). Owned by T8a/T8b.

T8b wires the T8a contract to T6's queue service (``paperz.queue.service``): every route requires
auth (``CurrentUser``), mutations run in the request session and **commit in the route**, so the
service's ``paperz_events`` NOTIFY payloads are delivered on commit. ``LookupError`` from the
service maps to 404, ``ValueError`` to 409. ``GET /queue`` additionally passes the app's Postgres
``CircuitBreakerRepo`` (wired in ``main.py``'s lifespan) so the overview lists paused sources.

Exploration-run counts come from ``exploration_runs.counts`` (kept up to date by T7's explore
step; until T7 lands the rows are zeroed at creation by ``POST /papers``).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import CurrentUser
from paperz.contracts.repos import CircuitBreakerRepo
from paperz.core.db import get_session
from paperz.models.papers import Paper
from paperz.models.queue import ExplorationRun
from paperz.queue import service
from paperz.queue.service import authors_by_paper, citing_counts, list_item
from paperz.schemas.queue import (
    ExplorationRunCounts,
    ExplorationRunListResponse,
    ExplorationRunView,
    QueueItemPatch,
    QueueItemView,
    QueueOverview,
    QueuePauseRequest,
)

router = APIRouter(tags=["queue"])


async def get_breaker(request: Request) -> CircuitBreakerRepo:
    """The app's Postgres circuit-breaker repo (``app.state.breaker``, set in the lifespan)."""
    breaker: CircuitBreakerRepo = request.app.state.breaker
    return breaker


def _parse_cursor(cursor: str | None) -> int:
    if cursor is None:
        return 0
    try:
        offset = int(cursor)
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    if offset < 0:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        )
    return offset


async def _run_view(session: AsyncSession, run: ExplorationRun) -> ExplorationRunView:
    """One ``exploration_runs`` row as an ``ExplorationRunView`` (counts from ``run.counts``;
    T7's explore step keeps them up to date incrementally)."""
    seed = (await session.execute(select(Paper).where(Paper.id == run.seed_paper_id))).scalar_one()
    authors = await authors_by_paper(session, [seed.id])
    counts = await citing_counts(session, [seed.id])
    raw = run.counts or {}
    return ExplorationRunView(
        id=run.id,
        seed_paper=list_item(seed, authors.get(seed.id, []), citing_count=counts.get(seed.id, 0)),
        max_depth=run.max_depth,
        state=run.state,
        started_at=run.started_at,
        counts=ExplorationRunCounts(
            discovered=int(raw.get("discovered", 0)),
            queued=int(raw.get("queued", 0)),
            ready=int(raw.get("ready", 0)),
            needs_pdf=int(raw.get("needs_pdf", 0)),
            failed=int(raw.get("failed", 0)),
        ),
    )


@router.get("/queue", response_model=QueueOverview)
async def get_queue(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    breaker: Annotated[CircuitBreakerRepo, Depends(get_breaker)],
) -> QueueOverview:
    """The queue overview: running item, counts by state/depth, next items (claimable first,
    then parked and failed), ETA and paused sources."""
    return await service.get_overview(session, breaker=breaker)


@router.post("/queue/pause", response_model=QueueOverview)
async def pause_queue(
    body: QueuePauseRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    breaker: Annotated[CircuitBreakerRepo, Depends(get_breaker)],
) -> QueueOverview:
    """Pause claiming; the running item finishes its current step first."""
    await service.pause(session, reason=body.reason, by=user.id)
    await session.commit()
    return await service.get_overview(session, breaker=breaker)


@router.post("/queue/resume", response_model=QueueOverview)
async def resume_queue(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    breaker: Annotated[CircuitBreakerRepo, Depends(get_breaker)],
) -> QueueOverview:
    """Resume claiming."""
    await service.resume(session, by=user.id)
    await session.commit()
    return await service.get_overview(session, breaker=breaker)


@router.patch("/queue/items/{item_id}", response_model=QueueItemView)
async def patch_queue_item(
    item_id: UUID,
    body: QueueItemPatch,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> QueueItemView:
    """Bump (``priority`` set: moved above every open item), drop (``state: cancelled``) or retry
    (empty body: a ``failed`` item is re-enqueued at its original priority)."""
    try:
        if body.state == "cancelled":
            await service.drop(session, item_id, by=user.id)
        elif body.priority is not None:
            await service.bump(session, item_id, by=user.id)
        else:
            await service.retry(session, item_id)
        await session.commit()
        return await service.get_item_view(session, item_id)
    except LookupError:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="queue item not found"
        ) from None
    except ValueError as exc:
        raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail=str(exc)) from None


@router.get("/exploration-runs", response_model=ExplorationRunListResponse)
async def list_exploration_runs(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cursor: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ExplorationRunListResponse:
    """All exploration runs (one per seed a user added), newest first, cursor-paginated."""
    offset = _parse_cursor(cursor)
    rows = (
        (
            await session.execute(
                select(ExplorationRun)
                .order_by(ExplorationRun.started_at.desc(), ExplorationRun.id.desc())
                .offset(offset)
                .limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    items = [await _run_view(session, run) for run in rows[:limit]]
    return ExplorationRunListResponse(
        items=items, next_cursor=str(offset + limit) if has_more else None
    )


async def _run_action(
    run_id: UUID,
    action: str,
    user: CurrentUser,
    session: AsyncSession,
) -> ExplorationRunView:
    try:
        if action == "pause":
            run = await service.pause_run(session, run_id)
        elif action == "resume":
            run = await service.resume_run(session, run_id)
        else:
            run = await service.cancel_run(session, run_id)
        # Build the response before committing: the session may expire ORM objects on commit.
        view = await _run_view(session, run)
        await session.commit()
        return view
    except LookupError:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND, detail="exploration run not found"
        ) from None


@router.post("/exploration-runs/{run_id}/pause", response_model=ExplorationRunView)
async def pause_exploration_run(
    run_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ExplorationRunView:
    """Pause the run; its queued items are skipped while paused."""
    return await _run_action(run_id, "pause", user, session)


@router.post("/exploration-runs/{run_id}/resume", response_model=ExplorationRunView)
async def resume_exploration_run(
    run_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ExplorationRunView:
    """Resume a paused run."""
    return await _run_action(run_id, "resume", user, session)


@router.post("/exploration-runs/{run_id}/cancel", response_model=ExplorationRunView)
async def cancel_exploration_run(
    run_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ExplorationRunView:
    """Cancel the run and cancel its pending (queued/parked) items."""
    return await _run_action(run_id, "cancel", user, session)
