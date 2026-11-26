"""Tests for the T8a SSE stub: ``GET /events`` streams schema-valid example events (frames are
``EventEnvelope``-shaped and decode through ``contracts.events``) and then keeps the connection
open without closing it.

httpx's ``ASGITransport`` buffers the whole response body, which never completes for an infinite
stream, so the route test drives the ASGI app directly instead of using the ``client`` fixture."""

import asyncio
from collections.abc import AsyncIterator, MutableMapping
from typing import Any, cast

import pytest
from fastapi import FastAPI
from starlette.types import Message, Receive, Scope, Send

from paperz.api.events import KEEP_ALIVE_INTERVAL_S, example_events
from paperz.contracts.events import (
    PaperStatusChanged,
    QueueItemChanged,
    QueueStepChanged,
    decode_event,
)
from paperz.schemas.events import EventEnvelope, sse_frame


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


async def _drive_events(app: FastAPI, *, frames: int) -> tuple[int, str, list[tuple[str, str]]]:
    """Run ``GET /api/v1/events`` against the app, collect ``frames`` SSE frames, then disconnect.

    Returns ``(status, content_type, [(event, data), ...])``."""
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
    try:
        loop = asyncio.get_event_loop()
        deadline = loop.time() + 5
        while loop.time() < deadline:
            bodies = [m for m in messages if m["type"] == "http.response.body"]
            started = any(m["type"] == "http.response.start" for m in messages)
            if started and len(bodies) >= frames:
                break
            await asyncio.sleep(0.01)
        # The stub keeps the connection alive: no end-of-stream after the example frames.
        await asyncio.sleep(0.2)
        extra = [m for m in messages if m["type"] == "http.response.body"][frames:]
        assert not extra, "unexpected extra frames before the keep-alive interval"
    finally:
        disconnect.set()
        await asyncio.wait_for(task, timeout=5)

    start = next(m for m in messages if m["type"] == "http.response.start")
    headers = {k.decode(): v.decode() for k, v in start["headers"]}
    raw = b"".join(m["body"] for m in messages if m["type"] == "http.response.body")
    parsed: list[tuple[str, str]] = []
    for frame in raw.decode().split("\r\n\r\n"):
        event: str | None = None
        data: str | None = None
        for line in frame.split("\r\n"):
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        if event is not None and data is not None:
            parsed.append((event, data))
    return int(start["status"]), headers["content-type"], parsed[:frames]


async def test_events_streams_example_events_and_stays_open(app: FastAPI) -> None:
    expected = example_events()
    status, content_type, frames = await _drive_events(app, frames=len(expected))
    assert status == 200
    assert content_type.startswith("text/event-stream")
    assert len(frames) == len(expected)

    for (event_name, data), expected_event in zip(frames, expected, strict=True):
        payload = decode_event(data)
        assert event_name == payload.type == expected_event.type
        # Each frame is a valid EventEnvelope: id + event + data.
        envelope = EventEnvelope.model_validate({"id": "x", "event": event_name, "data": payload})
        assert envelope.data == payload

    assert isinstance(decode_event(frames[0][1]), QueueItemChanged)
    assert isinstance(decode_event(frames[1][1]), QueueStepChanged)
    assert isinstance(decode_event(frames[2][1]), PaperStatusChanged)
    assert [event for event, _ in frames] == ["queue.item", "queue.step", "paper.status"]


def test_sse_frame_shape() -> None:
    event = example_events()[0]
    frame = sse_frame(event, id="stub-1")
    assert set(frame) == {"id", "event", "data"}
    assert frame["event"] == event.type == "queue.item"
    assert decode_event(frame["data"]) == event


def test_keep_alive_interval_matches_design() -> None:
    assert KEEP_ALIVE_INTERVAL_S == 15


async def test_event_stream_generator_yields_examples_then_waits() -> None:
    """The route's stream yields exactly the example frames and then blocks (keep-alive)."""
    from paperz.api.events import stream_events

    response = await stream_events()
    stream = cast(AsyncIterator[dict[str, str]], response.body_iterator)
    expected = example_events()
    for expected_event in expected:
        frame = await asyncio.wait_for(anext(stream), timeout=2)
        assert frame["event"] == expected_event.type
        assert decode_event(frame["data"]) == expected_event
    # After the example events the stub waits KEEP_ALIVE_INTERVAL_S before a keep-alive comment.
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(anext(stream), timeout=1)
    aclose = getattr(stream, "aclose", None)
    if aclose is not None:
        await aclose()
