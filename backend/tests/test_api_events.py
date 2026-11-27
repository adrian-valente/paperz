"""Tests for the SSE events API (``paperz.api.events``, T8b): the ``EventHub`` LISTEN/NOTIFY
fan-out (including dropping slow subscribers), the auth requirement of ``GET /events``, and an
end-to-end test of the queued -> running -> done transition delivered as SSE frames over
**committed** data (NOTIFY only fires on real commits).

httpx's ``ASGITransport`` buffers the whole response body, which never completes for an infinite
stream, so the streaming tests drive the ASGI app directly.
"""

import asyncio
from collections.abc import AsyncIterator, MutableMapping
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from starlette.types import Message, Receive, Scope, Send

from paperz.api.events import (
    KEEP_ALIVE_INTERVAL_S,
    EventHub,
    asyncpg_dsn,
    stream_events,
)
from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.events import (
    PaperStatusChanged,
    QueueItemChanged,
    QueueStepChanged,
    decode_event,
)
from paperz.core.settings import Settings
from paperz.pipeline.base import Pipeline
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.fakes import fake_steps
from paperz.schemas.events import EventEnvelope
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db


def test_asyncpg_dsn_strips_the_sqlalchemy_driver() -> None:
    assert (
        asyncpg_dsn("postgresql+asyncpg://paperz:paperz@localhost:5432/paperz")
        == "postgresql://paperz:paperz@localhost:5432/paperz"
    )
    assert asyncpg_dsn("postgresql://x/y") == "postgresql://x/y"


def test_keep_alive_interval_matches_design() -> None:
    assert KEEP_ALIVE_INTERVAL_S == 15


async def test_events_route_requires_auth(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/events")
    assert response.status_code == 401


# --------------------------------------------------------------------------- EventHub fan-out
# ---------------------------------------------------------------------------


async def test_hub_fans_out_and_drops_slow_subscribers(
    settings: Settings, committed_db: CommittedDB
) -> None:
    hub = EventHub(settings.database_url, queue_size=2, poll_interval_s=0.01)
    await hub.start()
    await hub.wait_ready(timeout_s=10)
    fast = hub.subscribe()
    slow = hub.subscribe()
    try:
        sm = committed_db.sm
        # Publish events one at a time, draining the fast subscriber after each: the slow one is
        # never drained, so once its bound of 2 is exceeded it gets dropped.
        received: list[tuple[int, Any]] = []
        for n in range(4):
            paper = await committed_db.new_paper(**paper_kwargs(f"hub-{n}"))
            async with sm() as session, session.begin():
                await PgEnqueuer(session)(
                    paper_id=paper.id,
                    kind=QueueItemKind.PROCESS,
                    priority=10,
                    depth=0,
                    exploration_run_id=None,
                    enqueued_by=None,
                )
            received.append(await asyncio.wait_for(fast.get(), timeout=5))
        assert len(received) == 4
        assert [event.type for _, event in received] == ["queue.item"] * 4
        ids = [frame_id for frame_id, _ in received]
        assert ids == sorted(ids) and len(set(ids)) == 4
        assert all(isinstance(event, QueueItemChanged) for _, event in received)
        # the slow subscriber (never drained) was dropped once its queue filled up
        await asyncio.sleep(0.5)  # let the listener pump the notifications
        assert slow not in hub._subscribers
        assert fast in hub._subscribers
    finally:
        hub.unsubscribe(fast)
        hub.unsubscribe(slow)
        await hub.stop()
    assert not hub.ready


# --------------------------------------------------------------------------- SSE over ASGI
# ---------------------------------------------------------------------------


def _sse_scope() -> Scope:
    return cast(
        Scope,
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/v1/events",
            "raw_path": b"/api/v1/events",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"test")],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        },
    )


def _parse_frames(raw: bytes) -> list[tuple[str, str, str]]:
    """Parse complete SSE frames (``id``/``event``/``data`` lines) out of a raw body buffer."""
    frames: list[tuple[str, str, str]] = []
    for chunk in raw.decode().split("\r\n\r\n"):
        id_ = event = data = ""
        for line in chunk.split("\r\n"):
            if line.startswith("id: "):
                id_ = line[len("id: ") :]
            elif line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        if event and data:
            frames.append((id_, event, data))
    return frames


async def _drive_events(
    app: FastAPI, *, until: Any, timeout_s: float = 15.0
) -> tuple[int, str, list[tuple[str, str, str]]]:
    """Run ``GET /api/v1/events`` against the app in a task and collect frames until ``until``
    (a predicate on the parsed frames) is true or the deadline passes, then disconnect.

    Returns ``(status, content_type, frames)``. Only *complete* frames are parsed: the buffer's
    last chunk may be a frame still being written.
    """
    messages: list[MutableMapping[str, Any]] = []
    request_sent = False
    disconnect = asyncio.Event()

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return cast(Message, {"type": "http.request", "body": b"", "more_body": False})
        await disconnect.wait()
        return cast(Message, {"type": "http.disconnect"})

    async def send(message: Message) -> None:
        messages.append(message)

    task = asyncio.create_task(app(_sse_scope(), cast(Receive, receive), cast(Send, send)))
    frames: list[tuple[str, str, str]] = []
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            await asyncio.sleep(0.02)
            raw = b"".join(m["body"] for m in messages if m["type"] == "http.response.body")
            complete = raw.count(b"\r\n\r\n")
            frames = _parse_frames(raw[: raw.rfind(b"\r\n\r\n") + 4]) if complete else frames
            if frames and until(frames):
                break
    finally:
        disconnect.set()
        await asyncio.wait_for(task, timeout=5)

    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    return int(start["status"]), headers["content-type"], frames


async def test_sse_end_to_end_queued_running_done(
    api_app: FastAPI, authed: None, committed_db: CommittedDB
) -> None:
    """Committed data only: enqueue a paper (commits -> NOTIFY), run it through the dispatcher
    with fake steps, and collect the SSE frames the app's EventHub fans out."""
    hub: EventHub = api_app.state.event_hub
    await hub.wait_ready(timeout_s=10)

    def saw_done(frames: list[tuple[str, str, str]]) -> bool:
        for _, event_name, data in frames:
            if event_name != "queue.item":
                continue
            decoded = decode_event(data)
            if isinstance(decoded, QueueItemChanged) and decoded.state is QueueItemState.DONE:
                return True
        return False

    # Start streaming first and let the stream subscribe, so the initial enqueue's NOTIFY is
    # not missed (NOTIFY is only delivered to connections already LISTENing).
    driver = asyncio.create_task(_drive_events(api_app, until=saw_done))
    await asyncio.sleep(0.5)

    paper = await committed_db.new_paper(**paper_kwargs("sse-e2e"))
    sm = committed_db.sm
    async with sm() as session, session.begin():
        item_id = await PgEnqueuer(session)(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            priority=100,
            depth=0,
            exploration_run_id=None,
            enqueued_by=None,
        )

    config = DispatcherConfig(
        poll_interval_s=0.05,
        heartbeat_interval_s=0.1,
        stale_heartbeat_s=30.0,
        recover_interval_s=3600.0,
    )
    dispatcher = Dispatcher(sm, Pipeline(fake_steps()), config)
    claimed = await dispatcher.claim_next()
    assert claimed == item_id
    await dispatcher.process_claimed(claimed)

    status, content_type, frames = await asyncio.wait_for(driver, timeout=20)
    assert status == 200
    assert content_type.startswith("text/event-stream")
    assert frames, "no SSE frames received"

    events = [decode_event(data) for _, _, data in frames]
    # every frame is a valid EventEnvelope with event == data.type
    for (frame_id, event_name, _data), event in zip(frames, events, strict=True):
        envelope = EventEnvelope.model_validate(
            {"id": frame_id, "event": event_name, "data": event}
        )
        assert envelope.event == event.type == event_name
        assert frame_id.isdigit()

    item_events = [e for e in events if isinstance(e, QueueItemChanged)]
    assert [e.state for e in item_events] == [
        QueueItemState.QUEUED,
        QueueItemState.RUNNING,
        QueueItemState.DONE,
    ]
    assert all(e.item_id == item_id and e.paper_id == paper.id for e in item_events)
    step_events = [e for e in events if isinstance(e, QueueStepChanged)]
    assert [e.step for e in step_events] == ["resolve", "pdf_search", "parse", "analyze", "explore"]
    status_events = [e for e in events if isinstance(e, PaperStatusChanged)]
    assert status_events[-1].status is PaperStatus.READY
    # frame ids increase monotonically across the stream
    ids = [int(frame_id) for frame_id, _, _ in frames]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


async def test_stream_events_without_hub_only_sends_keep_alives(
    api_app: FastAPI, authed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No hub on app.state (database unreachable at startup): the stream stays open and only
    emits keep-alive comments."""
    api_app.state.event_hub = None
    monkeypatch.setattr("paperz.api.events.KEEP_ALIVE_INTERVAL_S", 0.05)
    response = await stream_events(request=cast(Any, _FakeRequest(api_app)), _user=TEST_USER)
    stream = cast(AsyncIterator[dict[str, str]], response.body_iterator)
    first = await asyncio.wait_for(anext(stream), timeout=5)
    second = await asyncio.wait_for(anext(stream), timeout=5)
    assert first == second == {"comment": "keep-alive"}
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        await aclose()


class _FakeRequest:
    """Minimal stand-in for the FastAPI Request the route only uses for ``app.state``."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
