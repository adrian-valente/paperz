"""Live events stream (design §9.4, §11). Owned by T8a/T8b.

T8a ships a **stub**: ``GET /events`` streams a couple of example events (fixed payloads built
from the same example ids as the papers/queue stubs) and then keeps the connection alive with
15 s comment keep-alives. T8b bridges Postgres ``LISTEN paperz_events`` to this stream. The
frame format is the contract: an :class:`~paperz.schemas.events.EventEnvelope` per frame, i.e.
SSE ``event:`` = ``data.type`` and ``data:`` = the JSON payload from ``contracts/events.py``.
"""

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter
from sse_starlette.sse import EventSourceResponse

from paperz.api.papers import DEPTH2_PAPER_ID, RUNNING_ITEM_ID, STUB_T4
from paperz.contracts.domain import PaperStatus, QueueItemState
from paperz.contracts.events import (
    Event,
    PaperStatusChanged,
    QueueItemChanged,
    QueueStepChanged,
)
from paperz.schemas.events import EventEnvelope, sse_frame

router = APIRouter(tags=["events"])

KEEP_ALIVE_INTERVAL_S = 15
"""Keep-alive cadence for the SSE stream (design §9.4; T8b uses the same interval)."""


def example_events() -> list[Event]:
    """The stub events: the running item started, its current step, and a paper status change."""
    return [
        QueueItemChanged(
            item_id=RUNNING_ITEM_ID,
            paper_id=DEPTH2_PAPER_ID,
            state=QueueItemState.RUNNING,
            priority=40,
        ),
        QueueStepChanged(
            item_id=RUNNING_ITEM_ID,
            paper_id=DEPTH2_PAPER_ID,
            step="pdf_search",
            started_at=STUB_T4,
        ),
        PaperStatusChanged(paper_id=DEPTH2_PAPER_ID, status=PaperStatus.PDF_SEARCH),
    ]


@router.get(
    "/events",
    response_class=EventSourceResponse,
    responses={
        200: {
            "model": EventEnvelope,
            "description": (
                "Server-sent events (`text/event-stream`). Each frame is an `EventEnvelope`: "
                "`event:` is `data.type`, `data:` the JSON payload of a "
                "`paperz.contracts.events` event."
            ),
        }
    },
)
async def stream_events() -> EventSourceResponse:
    """STUB (T8a): streams the example events, then keep-alive comments forever. T8b forwards
    events from the `paperz_events` NOTIFY channel."""

    async def stream() -> AsyncIterator[dict[str, str]]:
        for n, event in enumerate(example_events(), start=1):
            yield sse_frame(event, id=f"stub-{n}")
        while True:
            await asyncio.sleep(KEEP_ALIVE_INTERVAL_S)
            yield {"comment": "keep-alive"}

    return EventSourceResponse(stream(), ping=0)
