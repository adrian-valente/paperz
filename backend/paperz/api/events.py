"""Live events stream (design §9.4, §11). Owned by T8a/T8b.

T8b bridges Postgres ``LISTEN paperz_events`` to SSE. One shared asyncpg connection per app
(:class:`EventHub`, started in the lifespan — see ``paperz.main``) fans every NOTIFY payload out
to per-client bounded queues; slow clients are dropped (their ``EventSource`` reconnects and
re-fetches state). The frame format is the contract: an
:class:`~paperz.schemas.events.EventEnvelope` per frame, i.e. SSE ``event:`` = ``data.type`` and
``data:`` = the JSON payload from ``contracts/events.py``. When no event arrives for
``KEEP_ALIVE_INTERVAL_S`` the stream sends a comment keep-alive. The route requires auth.
"""

import asyncio
import contextlib
import itertools
import logging
from collections.abc import AsyncIterator

import asyncpg  # type: ignore[import-untyped]
from fastapi import APIRouter, Request
from sse_starlette.sse import EventSourceResponse

from paperz.auth.deps import CurrentUser
from paperz.contracts.events import EVENTS_CHANNEL, Event, decode_event
from paperz.schemas.events import EventEnvelope, sse_frame

router = APIRouter(tags=["events"])

KEEP_ALIVE_INTERVAL_S = 15
"""Keep-alive cadence for the SSE stream (design §9.4)."""

SUBSCRIBER_QUEUE_SIZE = 1000
"""Per-client bound: a subscriber that falls this far behind is dropped."""

LISTEN_POLL_INTERVAL_S = 0.05
"""asyncpg dispatches notifications while the connection reads, so the listener pumps a dummy
query at this interval to deliver them promptly."""

RECONNECT_DELAY_S = 5.0
"""How long the listener waits before reconnecting after a lost connection."""

logger = logging.getLogger("paperz.api.events")


def asyncpg_dsn(database_url: str) -> str:
    """``postgresql+asyncpg://...`` -> ``postgresql://...`` (asyncpg's own URL scheme)."""
    prefix = "postgresql+asyncpg://"
    if database_url.startswith(prefix):
        return "postgresql://" + database_url[len(prefix) :]
    return database_url


class EventHub:
    """One shared ``LISTEN paperz_events`` connection per app, fanned out to per-client queues.

    ``start()`` spawns the listener task (it reconnects on failure, so the lifespan never
    blocks on it); ``stop()`` cancels it and closes the connection. ``subscribe()`` returns the
    bounded queue a client's SSE stream reads; when the queue is full the subscriber is dropped
    ("drop slow clients") — its client reconnects via ``EventSource`` and re-fetches state.
    """

    def __init__(
        self,
        database_url: str,
        *,
        queue_size: int = SUBSCRIBER_QUEUE_SIZE,
        poll_interval_s: float = LISTEN_POLL_INTERVAL_S,
        reconnect_delay_s: float = RECONNECT_DELAY_S,
    ) -> None:
        self._dsn = asyncpg_dsn(database_url)
        self._queue_size = queue_size
        self._poll_interval_s = poll_interval_s
        self._reconnect_delay_s = reconnect_delay_s
        self._subscribers: set[asyncio.Queue[tuple[int, Event]]] = set()
        self._ids = itertools.count(1)
        self._task: asyncio.Task[None] | None = None
        self._conn: asyncpg.Connection | None = None
        self._ready = asyncio.Event()
        self._stopping = False

    @property
    def ready(self) -> bool:
        """Whether the LISTEN connection is currently established."""
        return self._ready.is_set()

    async def start(self) -> None:
        """Start the background listener task (no-op when already running)."""
        if self._task is not None:
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="paperz-event-hub")

    async def stop(self) -> None:
        """Cancel the listener task and close the connection."""
        self._stopping = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await self._close_conn()

    async def wait_ready(self, timeout_s: float = 5.0) -> None:
        """Wait until the LISTEN connection is established (tests wait on this)."""
        await asyncio.wait_for(self._ready.wait(), timeout_s)

    def subscribe(self) -> "asyncio.Queue[tuple[int, Event]]":
        """A new per-client queue receiving ``(frame_id, event)`` for every published event."""
        queue: asyncio.Queue[tuple[int, Event]] = asyncio.Queue(maxsize=self._queue_size)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: "asyncio.Queue[tuple[int, Event]]") -> None:
        self._subscribers.discard(queue)

    def _dispatch(self, payload: str) -> None:
        """NOTIFY callback: decode the payload and fan it out to the subscriber queues."""
        try:
            event = decode_event(payload)
        except Exception:
            logger.warning("dropping malformed event payload on %s", EVENTS_CHANNEL, exc_info=True)
            return
        frame_id = next(self._ids)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait((frame_id, event))
            except asyncio.QueueFull:
                logger.warning("dropping slow SSE subscriber (%d events queued)", queue.qsize())
                self._subscribers.discard(queue)

    async def _close_conn(self) -> None:
        conn, self._conn = self._conn, None
        self._ready.clear()
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()

    async def _run(self) -> None:
        """Connect, LISTEN, and pump reads so notifications are dispatched; reconnect on error."""
        while not self._stopping:
            try:
                conn = await asyncpg.connect(self._dsn)
                await conn.execute(f"LISTEN {EVENTS_CHANNEL}")
                await conn.add_listener(
                    EVENTS_CHANNEL,
                    lambda _conn, _pid, _channel, payload: self._dispatch(payload),
                )
                self._conn = conn
                self._ready.set()
                logger.info("listening on Postgres channel %s", EVENTS_CHANNEL)
                while not self._stopping:
                    # asyncpg runs listener callbacks while the connection reads; this dummy
                    # query is the read pump that delivers the notifications.
                    await conn.execute("SELECT 1")
                    await asyncio.sleep(self._poll_interval_s)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if not self._stopping:
                    logger.warning(
                        "event listener failed (%s); reconnecting in %.0fs",
                        exc,
                        self._reconnect_delay_s,
                    )
                    await asyncio.sleep(self._reconnect_delay_s)
            finally:
                await self._close_conn()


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
async def stream_events(request: Request, _user: CurrentUser) -> EventSourceResponse:
    """Stream ``paperz_events`` NOTIFY payloads as SSE frames, with a 15 s keep-alive."""
    hub: EventHub | None = getattr(request.app.state, "event_hub", None)

    async def stream() -> AsyncIterator[dict[str, str]]:
        if hub is None:
            # No listener (the database was unreachable at startup): keep the connection open
            # with keep-alives only.
            while True:
                await asyncio.sleep(KEEP_ALIVE_INTERVAL_S)
                yield {"comment": "keep-alive"}
        queue = hub.subscribe()
        try:
            while True:
                try:
                    frame_id, event = await asyncio.wait_for(
                        queue.get(), timeout=KEEP_ALIVE_INTERVAL_S
                    )
                except TimeoutError:
                    yield {"comment": "keep-alive"}
                else:
                    yield sse_frame(event, id=str(frame_id))
        finally:
            hub.unsubscribe(queue)

    return EventSourceResponse(stream(), ping=0)
