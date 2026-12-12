"""Queue API (design §6.7, §11).

The routes wrap the queue service (``paperz.queue.service``): every route requires auth
(``CurrentUser``), mutations run in the request session and **commit in the route**, so the
service's ``paperz_events`` NOTIFY payloads are delivered on commit. ``LookupError`` from the
service maps to 404, ``ValueError`` to 409. ``GET /queue`` additionally passes the app's Postgres
``CircuitBreakerRepo`` (wired in ``main.py``'s lifespan) so the overview lists paused sources.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import outputs as analysis
from paperz.admin.usage import queue_estimated_cost_usd
from paperz.auth.deps import CurrentUser
from paperz.contracts.repos import CircuitBreakerRepo
from paperz.core.db import get_session
from paperz.queue import service
from paperz.schemas.papers import PaperListItem
from paperz.schemas.queue import (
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


@router.get("/queue", response_model=QueueOverview)
async def get_queue(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    breaker: Annotated[CircuitBreakerRepo, Depends(get_breaker)],
) -> QueueOverview:
    """The queue overview: running item, counts by state, next items (claimable first,
    then parked and failed), ETA, estimated remaining LLM cost and paused sources.

    ``estimated_cost_usd`` (design §6.7) is the estimated remaining LLM
    cost — pending (queued) ``process``/``reprocess`` items x observed OA rate x median cost per
    analyzed paper from ``llm_usage`` — ``null`` when no per-paper cost data exists yet. The
    embedded paper list items also carry their effective ``primary_type`` (one batched query).
    """
    overview = await service.get_overview(session, breaker=breaker)
    overview.estimated_cost_usd = await queue_estimated_cost_usd(session)
    paper_items: list[PaperListItem] = []
    if overview.running is not None:
        paper_items.append(overview.running.paper)
    paper_items.extend(item.paper for item in overview.next_items)
    await analysis.attach_primary_types(session, paper_items)
    return overview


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
