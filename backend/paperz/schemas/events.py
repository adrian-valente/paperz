"""SSE envelope for live events (design §9.4, §11).

``GET /events`` streams ``text/event-stream`` frames. Each frame is an :class:`EventEnvelope`:
``event`` is the event type and ``data`` is the payload model from ``paperz.contracts.events``
(the discriminated union published on the ``paperz_events`` Postgres channel). Events carry ids
and states only — clients re-fetch what they display.
"""

from pydantic import BaseModel

from paperz.contracts.events import Event, encode_event

__all__ = ["Event", "EventEnvelope", "sse_frame"]


class EventEnvelope(BaseModel):
    """One SSE frame of ``GET /events``."""

    id: str
    """Frame id (SSE ``id:`` line), used by EventSource for Last-Event-ID on reconnect."""
    event: str
    """SSE ``event:`` line; always equal to ``data.type``."""
    data: Event
    """The event payload (discriminated on ``type``)."""


def sse_frame(event: Event, *, id: str) -> dict[str, str]:
    """Build the dict yielded to ``sse-starlette`` for one event."""
    return {"id": id, "event": event.type, "data": encode_event(event)}
