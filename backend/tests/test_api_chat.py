"""API tests for the sprint-7 chat routes (``paperz.api.chat``).

Marked ``db``. The app is the shared ``test_api_support`` one with ``current_user`` overridden per
test and ``get_session`` overridden with the savepoint-wrapped session. The chat dependencies are
overridden too: ``get_chat_store`` with a ``PgChatStore`` whose sessionmaker is bound to the test
connection (so the store's own short sessions join the rolled-back transaction), and
``get_chat_harness`` with a scripted ``FakeChatHarness`` (with ``hold`` for the re-attach and Stop
tests); one section uses the ``InMemoryChatStore`` pair directly.

httpx's ``ASGITransport`` buffers a whole response body, so streams that are read *while running*
(re-attach, keep-alive) drive the ASGI app directly, like ``test_api_events.py``; streams that end
with the turn are read through httpx once complete.
"""

import asyncio
import json
import uuid
from collections.abc import Callable, Iterator, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.types import Message, Scope

from paperz.api.chat import get_chat_harness, get_chat_store
from paperz.auth.deps import current_user
from paperz.chat.store import PgChatStore
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.chat import (
    ChatScope,
    ProposalMode,
    ProposalRecord,
    ProposalStatus,
    TurnStatus,
)
from paperz.contracts.domain import PaperStatus, UserRole
from paperz.contracts.fakes import FakeChatHarness, InMemoryChatStore
from paperz.models.papers import Paper
from paperz.models.users import User
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export


class _SavepointSession(AsyncSession):
    """The test's single session on the shared test connection. The chat store's "sessions"
    are this same session (see ``_SharedSessionmaker`` below), so only one savepoint exists at
    a time and PostgreSQL's LIFO savepoint rule can never be violated — the race CI hit on a
    slow runner (a RELEASE SAVEPOINT from one session destroying another session's savepoint) is
    impossible by construction. The streaming routes' rule-6 ``close()`` lands here and must
    not roll back (that would undo the store's uncommitted writes), so it releases the
    savepoint instead (a commit), keeping the work in the test's outer transaction, which the
    fixture rolls back at teardown."""

    async def close(self) -> None:
        await self.commit()


class _SharedSessionCtx:
    """Context-manager facade: ``async with sm() as s`` / ``async with sm.begin() as s`` yield
    the shared session without opening a second one (no new savepoint, no close)."""

    def __init__(self, session: Any, *, begin: bool) -> None:
        self._session = session
        self._begin = begin

    async def __aenter__(self) -> Any:
        return self._session

    async def __aexit__(self, *exc: Any) -> None:
        if exc[0] is None:
            # begin()-mode exit commits (releases the savepoint, keeps the work)
            await self._session.commit()
        # read-mode exit: no-op — never close the shared session mid-test


class _SharedSessionmaker:
    """A sessionmaker facade over the test's one shared session, so the store's short sessions
    and the request session are literally the same session (production gives each its own
    pooled connection)."""

    def __init__(self, session: Any) -> None:
        self._session = session

    def __call__(self) -> Any:
        return _SharedSessionCtx(self._session, begin=False)

    def begin(self) -> Any:
        return _SharedSessionCtx(self._session, begin=True)


@pytest.fixture
async def db(api_app: FastAPI) -> Any:
    """Like ``test_api_support.db`` (savepoint-wrapped session the routes use via the
    ``get_session`` override, rolled back after the test), but a ``_SavepointSession`` whose
    ``close()`` releases instead of rolling back."""
    from paperz.core.db import get_session

    engine = api_app.state.engine
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = _SavepointSession(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

        async def override_get_session() -> Any:
            yield session

        api_app.dependency_overrides[get_session] = override_get_session
        try:
            session.add(
                User(
                    id=TEST_USER.id,
                    email=TEST_USER.email,
                    password_hash="not-a-real-hash",
                    name=TEST_USER.name,
                    role=TEST_USER.role,
                )
            )
            await session.flush()
            yield session
        finally:
            api_app.dependency_overrides.pop(get_session, None)
            await session.close()
            await transaction.rollback()


pytestmark = pytest.mark.db
REPLY = "Fifteen percent of tokens."
BASE = "/api/v1/chat"

OTHER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="chat-other@example.com",
    name="Otto Other",
    role=UserRole.MEMBER,
    via="token",
)


@pytest.fixture
async def users(db: AsyncSession) -> dict[str, AuthenticatedUser]:
    db.add(
        User(
            id=OTHER.id,
            email=OTHER.email,
            password_hash="not-a-real-hash",
            name=OTHER.name,
            role=OTHER.role,
        )
    )
    await db.flush()
    await db.commit()  # release the savepoint: the streaming routes close the request session
    return {"admin": TEST_USER, "other": OTHER}


@pytest.fixture
def as_user(api_app: FastAPI) -> Iterator[Callable[[AuthenticatedUser], None]]:
    def _set(user: AuthenticatedUser) -> None:
        api_app.dependency_overrides[current_user] = lambda: user

    yield _set
    api_app.dependency_overrides.pop(current_user, None)


@pytest.fixture
async def chat_store(api_app: FastAPI, db: AsyncSession) -> Any:
    """A ``PgChatStore`` whose "sessionmaker" is the facade over the test's one shared request
    session (``_SharedSessionmaker``), so the store's short sessions and the request session are
    the same session and only one savepoint exists at a time on the shared connection."""
    # The store's "sessions" are the test's one shared request session (see
    # _SharedSessionmaker): a single session means a single savepoint at a time on the shared
    # connection, so the store and the routes can never interleave savepoints.
    sessionmaker = cast(Any, _SharedSessionmaker(db))  # facade over the shared session
    store = PgChatStore(sessionmaker)
    api_app.dependency_overrides[get_chat_store] = lambda: store
    yield store
    api_app.dependency_overrides.pop(get_chat_store, None)


@pytest.fixture
def harness_factory(api_app: FastAPI, chat_store: Any) -> Iterator[Callable[..., FakeChatHarness]]:
    def _make(**kwargs: Any) -> FakeChatHarness:
        harness = FakeChatHarness(chat_store, **kwargs)
        api_app.dependency_overrides[get_chat_harness] = lambda: harness
        api_app.state.chat_harness = harness  # like the production get_chat_harness
        return harness

    yield _make
    api_app.dependency_overrides.pop(get_chat_harness, None)


@pytest.fixture
def chat_harness(harness_factory: Callable[..., FakeChatHarness]) -> FakeChatHarness:
    return harness_factory(reply=REPLY, cost_usd=0.002)


@pytest.fixture
def mem(api_app: FastAPI) -> Any:
    """The in-memory pair: ``InMemoryChatStore`` + ``FakeChatHarness`` over it."""
    store = InMemoryChatStore()
    harness = FakeChatHarness(store, reply=REPLY)
    api_app.dependency_overrides[get_chat_store] = lambda: store
    api_app.dependency_overrides[get_chat_harness] = lambda: harness
    yield store, harness
    api_app.dependency_overrides.pop(get_chat_store, None)
    api_app.dependency_overrides.pop(get_chat_harness, None)


# --- helpers ---------------------------------------------------------------------------


async def _paper(db: AsyncSession, *, in_library: bool = True, title: str = "BERT") -> Paper:
    paper = Paper(title=title, status=PaperStatus.READY, in_library=in_library)
    db.add(paper)
    await db.flush()
    await db.commit()  # release the savepoint: the streaming routes close the request session
    return paper


async def _create(
    client: httpx.AsyncClient, *, scope: str = "library", paper_id: UUID | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"scope": scope}
    if paper_id is not None:
        body["paper_id"] = str(paper_id)
    response = await client.post(f"{BASE}/conversations", json=body)
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


async def _send(
    client: httpx.AsyncClient,
    conversation_id: Any,
    *,
    content: str = "What masking ratio does BERT use?",
    client_message_id: str | None = None,
) -> httpx.Response:
    return await client.post(
        f"{BASE}/conversations/{conversation_id}/messages",
        json={
            "content": content,
            "client_message_id": client_message_id or uuid.uuid4().hex[:12],
        },
    )


@dataclass
class Frame:
    id: str
    event: str
    data: dict[str, Any]


def parse_sse(raw: str) -> tuple[list[Frame], list[str]]:
    """Parse the complete SSE frames (and keep-alive comments) out of a raw body."""
    frames: list[Frame] = []
    comments: list[str] = []
    for chunk in raw.split("\r\n\r\n"):
        id_ = event = data = ""
        for line in chunk.split("\r\n"):
            if line.startswith("id: "):
                id_ = line[4:]
            elif line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = line[6:]
            elif line.startswith(":"):
                comments.append(line[1:].strip())
        if event and data:
            frames.append(Frame(id=id_, event=event, data=json.loads(data)))
    return frames, comments


def _scope(method: str, path: str, query_string: bytes = b"", body: bytes = b"") -> Scope:
    headers: list[tuple[bytes, bytes]] = [(b"host", b"test")]
    if body:
        headers.append((b"content-length", str(len(body)).encode()))
        headers.append((b"content-type", b"application/json"))
    return cast(
        Scope,
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query_string,
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("test", 80),
        },
    )


async def _drive(
    app: FastAPI,
    *,
    method: str,
    path: str,
    query_string: bytes = b"",
    body: bytes = b"",
    until: Any = None,
    timeout_s: float = 15.0,
    while_streaming: Any = None,
) -> tuple[int, list[Frame], list[str]]:
    """Run one request against the app in a task and collect the SSE frames written so far, until
    ``until(frames, comments)`` is true or the deadline passes; then disconnect. Returns
    ``(status, frames, comments)``."""
    messages: list[MutableMapping[str, Any]] = []
    request_sent = False
    disconnect = asyncio.Event()

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return cast(Message, {"type": "http.request", "body": body, "more_body": False})
        await disconnect.wait()
        return cast(Message, {"type": "http.disconnect"})

    async def send(message: Message) -> None:
        messages.append(message)

    task = asyncio.create_task(app(_scope(method, path, query_string, body), receive, send))
    frames: list[Frame] = []
    comments: list[str] = []
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while loop.time() < deadline:
            await asyncio.sleep(0.02)
            raw = b"".join(
                m["body"] for m in messages if m["type"] == "http.response.body"
            ).decode()
            end = raw.rfind("\r\n\r\n")
            if end >= 0:
                frames, comments = parse_sse(raw[: end + 4])
            if while_streaming is not None:
                while_streaming(frames, comments)
            if until is not None and until(frames, comments):
                break
    finally:
        disconnect.set()
        await asyncio.wait_for(task, timeout=5)
    start = next(m for m in messages if m["type"] == "http.response.start")
    return int(start["status"]), frames, comments


# --- auth and validation ----------------------------------------------------------------


async def test_chat_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(f"{BASE}/conversations")).status_code == 401
    assert (
        await client.post(f"{BASE}/conversations", json={"scope": "library"})
    ).status_code == 401
    turn = uuid.uuid4()
    assert (await client.get(f"{BASE}/turns/{turn}/events")).status_code == 401
    assert (await client.post(f"{BASE}/turns/{turn}/cancel")).status_code == 401
    message = uuid.uuid4()
    assert (await client.get(f"{BASE}/messages/{message}/steps")).status_code == 401
    proposal = uuid.uuid4()
    assert (await client.post(f"{BASE}/proposals/{proposal}/confirm", json={})).status_code == 401
    assert (await client.post(f"{BASE}/proposals/{proposal}/reject")).status_code == 401


async def test_validation_422(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    created = await _create(client)
    # message body
    assert (await _send(client, created["id"], content="")).status_code == 422
    response = await client.post(
        f"{BASE}/conversations/{created['id']}/messages",
        json={"content": "hi", "client_message_id": "short"},
    )
    assert response.status_code == 422
    # create body
    assert (await client.post(f"{BASE}/conversations", json={"scope": "paper"})).status_code == 422
    assert (
        await client.post(
            f"{BASE}/conversations", json={"scope": "library", "paper_id": str(uuid.uuid4())}
        )
    ).status_code == 422
    assert (
        await client.post(f"{BASE}/conversations", json={"scope": "nonsense"})
    ).status_code == 422
    # rename body
    assert (
        await client.patch(f"{BASE}/conversations/{created['id']}", json={"title": ""})
    ).status_code == 422
    # query params
    assert (await client.get(f"{BASE}/conversations", params={"limit": 0})).status_code == 422
    assert (
        await client.get(f"{BASE}/conversations", params={"cursor": "garbage"})
    ).status_code == 422
    assert (
        await client.get(f"{BASE}/turns/{uuid.uuid4()}/events", params={"after_seq": -1})
    ).status_code == 422


# --- create, list, detail, rename, delete ----------------------------------------------


async def test_create_list_detail_rename_delete(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db, title="Attention Is All You Need")
    library = await _create(client)
    scoped = await _create(client, scope="paper", paper_id=paper.id)

    assert library["scope"] == "library" and library["paper"] is None
    assert scoped["scope"] == "paper"
    assert scoped["paper"]["id"] == str(paper.id) and scoped["paper"]["title"] == paper.title
    assert scoped["title"] == "" and scoped["message_count"] == 0

    # list: both (same updated_at in one transaction: the id breaks the tie, descending)
    response = await client.get(f"{BASE}/conversations")
    assert response.status_code == 200
    items = response.json()["items"]
    assert [i["id"] for i in items] == sorted([scoped["id"], library["id"]], reverse=True)
    scoped_item = next(i for i in items if i["id"] == scoped["id"])
    assert scoped_item["paper"]["id"] == str(paper.id)
    assert (await client.get(f"{BASE}/conversations", params={"scope": "paper"})).json()["items"][
        0
    ]["id"] == scoped["id"]
    assert (
        len(
            (await client.get(f"{BASE}/conversations", params={"scope": "library"})).json()["items"]
        )
        == 1
    )
    assert (await client.get(f"{BASE}/conversations", params={"paper_id": str(paper.id)})).json()[
        "items"
    ][0]["id"] == scoped["id"]
    assert (
        await client.get(f"{BASE}/conversations", params={"paper_id": str(uuid.uuid4())})
    ).json()["items"] == []

    # detail of a fresh conversation
    detail = (await client.get(f"{BASE}/conversations/{scoped['id']}")).json()
    assert detail["conversation"]["id"] == scoped["id"]
    assert detail["messages"] == [] and detail["pending_proposals"] == []
    assert detail["running_turn_id"] is None

    # rename
    renamed = (
        await client.patch(f"{BASE}/conversations/{scoped['id']}", json={"title": "Masking ratios"})
    ).json()
    assert renamed["title"] == "Masking ratios"

    # delete
    assert (await client.delete(f"{BASE}/conversations/{library['id']}")).status_code == 204
    assert (await client.get(f"{BASE}/conversations/{library['id']}")).status_code == 404
    remaining = (await client.get(f"{BASE}/conversations")).json()["items"]
    assert [i["id"] for i in remaining] == [scoped["id"]]


async def test_create_paper_scope_guards(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    unknown = uuid.uuid4()
    response = await client.post(
        f"{BASE}/conversations", json={"scope": "paper", "paper_id": str(unknown)}
    )
    assert response.status_code == 404
    reference = await _paper(db, in_library=False, title="A reference")
    response = await client.post(
        f"{BASE}/conversations", json={"scope": "paper", "paper_id": str(reference.id)}
    )
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"


async def test_list_cursor_pagination(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    ids = [(await _create(client))["id"] for _ in range(3)]
    # same updated_at within the test transaction: the order is (updated_at DESC, id DESC)
    expected = sorted(ids, reverse=True)
    first = await client.get(f"{BASE}/conversations", params={"limit": 2})
    body = first.json()
    assert [i["id"] for i in body["items"]] == expected[:2]
    assert body["next_cursor"]
    second = await client.get(
        f"{BASE}/conversations", params={"limit": 2, "cursor": body["next_cursor"]}
    )
    body2 = second.json()
    assert [i["id"] for i in body2["items"]] == expected[2:]
    assert body2["next_cursor"] is None


async def test_ownership_404_on_every_route(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="hi",
        client_message_id="owner-msg-1",
    )
    proposal = await chat_store.create_proposal(
        turn_id=turn.turn_id,
        user_id=users["admin"].id,
        paper_id=paper.id,
        mode=ProposalMode.APPEND,
        text="A note.",
    )
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assistant_id = next(m["id"] for m in detail["messages"] if m["role"] == "assistant")

    as_user(users["other"])
    assert (await client.get(f"{BASE}/conversations/{conversation['id']}")).status_code == 404
    assert (
        await client.patch(f"{BASE}/conversations/{conversation['id']}", json={"title": "x"})
    ).status_code == 404
    assert (await client.delete(f"{BASE}/conversations/{conversation['id']}")).status_code == 404
    assert (
        await _send(client, conversation["id"], client_message_id="other-msg-1")
    ).status_code == 404
    assert (await client.get(f"{BASE}/turns/{turn.turn_id}/events")).status_code == 404
    assert (await client.post(f"{BASE}/turns/{turn.turn_id}/cancel")).status_code == 404
    assert (await client.get(f"{BASE}/messages/{assistant_id}/steps")).status_code == 404
    assert (
        await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    ).status_code == 404
    assert (await client.post(f"{BASE}/proposals/{proposal.id}/reject")).status_code == 404
    # the other user's list does not show it
    assert (await client.get(f"{BASE}/conversations")).json()["items"] == []


async def test_deleting_a_paper_keeps_its_conversations(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    await db.delete(paper)
    await db.flush()
    items = (await client.get(f"{BASE}/conversations")).json()["items"]
    assert items[0]["id"] == conversation["id"] and items[0]["paper"] is None
    detail = await client.get(f"{BASE}/conversations/{conversation['id']}")
    assert detail.status_code == 200 and detail.json()["conversation"]["paper"] is None


# --- turns: SSE, re-attach, Stop, idempotent resend ---------------------------------------


async def test_send_message_streams_sse_frames(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    conversation = await _create(client)
    response = await _send(client, conversation["id"])
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames, comments = parse_sse(response.text)
    assert comments == []
    assert [f.event for f in frames] == ["turn.started"] + ["text.delta"] * 4 + [
        "citations",
        "turn.done",
    ]
    assert [f.id for f in frames] == [str(n) for n in range(1, len(frames) + 1)]
    started = frames[0].data
    assert started["conversation_id"] == conversation["id"]
    assert started["type"] == "turn.started"
    text = "".join(f.data["text"] for f in frames if f.event == "text.delta")
    assert text == REPLY
    done = frames[-1].data
    assert done["type"] == "turn.done" and done["status"] == "completed"
    assert done["cost_usd"] == pytest.approx(0.002)
    # the frame data carries the discriminator, and the SSE event line equals data.type
    for frame in frames:
        assert frame.data["type"] == frame.event
        assert frame.data["turn_id"] == started["turn_id"]

    # the stored state matches: detail shows both messages, the cost roll-up and the title.
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assistant = detail["messages"][1]
    assert assistant["content_md"] == REPLY
    assert assistant["status"] == "completed" and assistant["cost_usd"] == pytest.approx(0.002)
    assert assistant["turn_id"] == started["turn_id"]
    assert detail["conversation"]["title"] == "What masking ratio does BERT use?"
    assert detail["conversation"]["message_count"] == 2
    assert detail["conversation"]["total_cost_usd"] == pytest.approx(0.002)
    assert detail["conversation"]["last_message_preview"] == REPLY
    assert detail["running_turn_id"] is None


async def test_send_message_keep_alive_while_turn_is_held(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_user(users["admin"])
    hold = asyncio.Event()
    harness = harness_factory(reply=REPLY, hold=hold)
    conversation = await _create(client)
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    monkeypatch.setattr("paperz.api.chat.CHAT_KEEP_ALIVE_INTERVAL_S", 0.05)

    status, frames, comments = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation['id']}/messages",
        body=body,
        until=lambda frames, comments: bool(comments),
        timeout_s=10,
    )
    assert status == 200
    assert frames[0].event == "turn.started"
    assert frames[1].event == "text.delta"
    assert "keep-alive" in comments  # the held turn sends keep-alives
    finished = await _release_and_wait(
        hold, harness, frames[0].data["turn_id"], chat_store, conversation["id"]
    )
    assert finished.status is TurnStatus.COMPLETED


async def test_reattach_after_seq_2(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    hold = asyncio.Event()
    harness = harness_factory(reply=REPLY, hold=hold)
    conversation = await _create(client)
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation['id']}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 2,
        timeout_s=10,
    )
    assert status == 200 and len(frames) == 2
    turn_id = frames[0].data["turn_id"]
    hold.set()
    # let the held turn's task finish before the next request (deterministic teardown)
    await asyncio.wait_for(harness.tasks[UUID(turn_id)], timeout=5)
    # re-attach after the last frame seen: only the frames after seq 2, then the live ones.
    response = await client.get(f"{BASE}/turns/{turn_id}/events", params={"after_seq": 2})
    assert response.status_code == 200
    reattached, _ = parse_sse(response.text)
    assert [f.id for f in reattached] == [str(n) for n in range(3, 3 + len(reattached))]
    assert reattached[0].event == "text.delta"
    assert reattached[-1].event == "turn.done" and reattached[-1].data["status"] == "completed"
    assert (
        "".join(f.data["text"] for f in reattached if f.event == "text.delta")
        == REPLY[
            len(frames[1].data["text"]) :  # the first delta was already seen
        ]
    )


async def test_stop_cancels_the_held_turn(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    hold = asyncio.Event()
    harness_factory(reply=REPLY, hold=hold)
    conversation = await _create(client)
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    # start the turn and read its first frame, then disconnect: the turn keeps running (held)
    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation['id']}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 1,
        timeout_s=10,
    )
    assert status == 200 and frames[0].event == "turn.started"
    turn_id = frames[0].data["turn_id"]
    # Stop cancels it
    response = await client.post(f"{BASE}/turns/{turn_id}/cancel")
    assert response.status_code == 202
    hold.set()
    frames_response = await client.get(f"{BASE}/turns/{turn_id}/events")
    frames, _ = parse_sse(frames_response.text)
    assert frames[-1].event == "turn.done"
    assert frames[-1].data["status"] == "cancelled"
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert detail["running_turn_id"] is None
    assert detail["messages"][1]["status"] == "cancelled"


async def test_resend_same_client_message_id_is_idempotent(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    conversation = await _create(client)
    first = await _send(client, conversation["id"], client_message_id="resend-1")
    frames_first, _ = parse_sse(first.text)
    assert frames_first[-1].event == "turn.done"
    second = await _send(client, conversation["id"], client_message_id="resend-1")
    assert second.status_code == 200
    frames_second, _ = parse_sse(second.text)
    # no second turn ran: the stored conversation still has one user + one assistant message.
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert detail["conversation"]["message_count"] == 2
    assert len({m["turn_id"] for m in detail["messages"]}) == 1
    assert frames_second[-1].event == "turn.done"
    assert frames_second[-1].data["turn_id"] == frames_first[0].data["turn_id"]


async def test_turn_events_stored_state_when_not_in_this_process(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    api_app: FastAPI,
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    harness_factory(reply=REPLY, cost_usd=0.002)
    conversation = await _create(client)
    response = await _send(client, conversation["id"])
    frames, _ = parse_sse(response.text)
    turn_id = frames[0].data["turn_id"]
    assert frames[-1].event == "turn.done"
    # a fresh harness in this process does not know the turn: the stored state answers.
    harness_factory(reply=REPLY)
    response = await client.get(f"{BASE}/turns/{turn_id}/events", params={"after_seq": 4})
    assert response.status_code == 200
    stored, _ = parse_sse(response.text)
    assert len(stored) == 1
    assert stored[0].event == "turn.done" and stored[0].id == "5"
    assert stored[0].data["status"] == "completed"
    assert stored[0].data["cost_usd"] == pytest.approx(0.002)
    assert stored[0].data["steps"] == 1 and stored[0].data["tool_calls"] == 0
    assert stored[0].data["turn_id"] == turn_id


async def test_send_message_with_in_memory_store_and_harness(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    mem: Any,
) -> None:
    store, _harness = mem
    as_user(users["admin"])
    conversation = await store.create_conversation(
        user_id=users["admin"].id, scope=ChatScope.LIBRARY, paper_id=None
    )
    response = await _send(client, conversation.id)
    assert response.status_code == 200
    frames, _ = parse_sse(response.text)
    assert frames[0].event == "turn.started" and frames[-1].event == "turn.done"
    assert frames[-1].data["status"] == "completed"
    # another user's conversation: 404
    other_conversation = await store.create_conversation(
        user_id=uuid.uuid4(),
        scope=ChatScope.LIBRARY,
        paper_id=None,
    )
    assert (await _send(client, other_conversation.id)).status_code == 404


# --- steps ------------------------------------------------------------------------------


async def test_message_steps(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    from paperz.contracts.chat import Evidence, StepRecord, ToolCallRecord

    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    # a turn still running (the harness is not involved): record_step applies
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="What ratio?",
        client_message_id="steps-msg-1",
    )
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assistant_id = next(m["id"] for m in detail["messages"] if m["role"] == "assistant")
    turn_id = str(turn.turn_id)
    await chat_store.record_step(
        turn_id=UUID(turn_id),
        step=StepRecord(
            step=1,
            tool_calls=[
                ToolCallRecord(
                    call_id="call-1",
                    tool_name="read_paper",
                    arguments={"paper": "devlin2019bert", "pages": "4-6"},
                    result={"text": "bounded result"},
                    evidence=[
                        Evidence(
                            paper_id=paper.id,
                            citation_key="devlin2019bert",
                            page_from=4,
                            page_to=6,
                            kind="passage",
                        )
                    ],
                    label="Read pp. 4-6",
                    summary="pp. 4-6",
                    duration_ms=87,
                ),
                ToolCallRecord(
                    call_id="call-2",
                    tool_name="unknown_tool",
                    arguments={},
                    result={"error": {"code": "unknown_tool"}},
                    is_error=True,
                    duration_ms=1,
                ),
            ],
        ),
    )
    response = await client.get(f"{BASE}/messages/{assistant_id}/steps")
    assert response.status_code == 200
    body = response.json()
    assert body["message_id"] == assistant_id
    assert len(body["tool_calls"]) == 2
    assert [c["call_id"] for c in body["tool_calls"]] == ["call-1", "call-2"]  # ordinal order
    first = body["tool_calls"][0]
    assert first["step"] == 1 and first["call_id"] == "call-1" and first["name"] == "read_paper"
    assert first["arguments"] == {"paper": "devlin2019bert", "pages": "4-6"}
    assert first["result"] == {"text": "bounded result"}
    assert first["is_error"] is False and first["duration_ms"] == 87
    assert body["tool_calls"][1]["is_error"] is True

    # the detail view carries the tool activity of the answer
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    activity = detail["messages"][1]["tool_activity"]
    assert [a["name"] for a in activity] == ["read_paper", "unknown_tool"]
    assert activity[0]["label"] == "Read pp. 4-6" and activity[0]["summary"] == "pp. 4-6"
    assert activity[1]["is_error"] is True


# --- proposals: confirm / reject ---------------------------------------------------------


async def _proposal(
    chat_store: Any,
    *,
    user_id: UUID,
    paper_id: UUID,
    conversation_id: UUID,
    mode: ProposalMode = ProposalMode.APPEND,
    text: str = "Masking ratio: 15%.",
    client_message_id: str = "proposal-1",
) -> ProposalRecord:
    turn = await chat_store.begin_turn(
        conversation_id=conversation_id,
        user_id=user_id,
        content="note this",
        client_message_id=client_message_id,
    )
    return cast(
        ProposalRecord,
        await chat_store.create_proposal(
            turn_id=turn.turn_id,
            user_id=user_id,
            paper_id=paper_id,
            mode=mode,
            text=text,
        ),
    )


async def _put_note(client: httpx.AsyncClient, paper_id: UUID, note_md: str) -> None:
    response = await client.put(f"/api/v1/papers/{paper_id}/notes", json={"note_md": note_md})
    assert response.status_code == 200, response.text


async def _note_row(db: AsyncSession, user_id: UUID, paper_id: UUID) -> Any:
    from paperz.models.users import UserPaperState

    return await db.get(UserPaperState, (user_id, paper_id))


async def test_confirm_append_replace_and_edited(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    await _put_note(client, paper.id, "Old note.")

    append = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
        mode=ProposalMode.APPEND,
        text="Masking ratio: 15%.",
        client_message_id="p-append",
    )
    response = await client.post(f"{BASE}/proposals/{append.id}/confirm", json={})
    assert response.status_code == 200
    body = response.json()
    assert body["proposal"]["status"] == "confirmed"
    assert body["proposal"]["paper"]["id"] == str(paper.id)
    assert body["note"]["note_md"] == "Old note.\n\nMasking ratio: 15%."
    row = await _note_row(db, users["admin"].id, paper.id)
    assert row is not None and row.note_md == "Old note.\n\nMasking ratio: 15%."

    # idempotent: confirming again returns the same note, it does not append again.
    response = await client.post(f"{BASE}/proposals/{append.id}/confirm", json={})
    assert response.status_code == 200
    assert response.json()["note"]["note_md"] == "Old note.\n\nMasking ratio: 15%."

    replace = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
        mode=ProposalMode.REPLACE,
        text="Only this.",
        client_message_id="p-replace",
    )
    response = await client.post(f"{BASE}/proposals/{replace.id}/confirm", json={})
    assert response.json()["note"]["note_md"] == "Only this."

    edited = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
        mode=ProposalMode.APPEND,
        text="Ignored proposal text.",
        client_message_id="p-edited",
    )
    response = await client.post(
        f"{BASE}/proposals/{edited.id}/confirm", json={"text": "Edited text."}
    )
    assert response.status_code == 200
    assert response.json()["note"]["note_md"] == "Only this.\n\nEdited text."

    # a pending proposal shows in the detail view
    pending = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
        text="Pending one.",
        client_message_id="p-pending",
    )
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert [p["id"] for p in detail["pending_proposals"]] == [str(pending.id)]
    assert detail["pending_proposals"][0]["text"] == "Pending one."
    assert detail["running_turn_id"] is not None


async def test_confirm_409_when_the_note_changed_since_the_proposal(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    proposal = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
    )
    # the note is edited after the proposal was made (updated_at moves)
    await _put_note(client, paper.id, "Changed meanwhile.")
    response = await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error"] == "note_changed_since_proposal"
    assert detail["note"]["note_md"] == "Changed meanwhile."
    # the note is never overwritten
    row = await _note_row(db, users["admin"].id, paper.id)
    assert row is not None and row.note_md == "Changed meanwhile."

    # a note created after the proposal (snapshot NULL) also conflicts
    paper2 = await _paper(db, title="Second paper")
    conversation2 = await _create(client, scope="paper", paper_id=paper2.id)
    proposal2 = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper2.id,
        conversation_id=UUID(conversation2["id"]),
        client_message_id="p-newnote",
    )
    await _put_note(client, paper2.id, "Created after.")
    assert (
        await client.post(f"{BASE}/proposals/{proposal2.id}/confirm", json={})
    ).status_code == 409


async def test_reject_and_decision_conflicts(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    proposal = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
    )
    response = await client.post(f"{BASE}/proposals/{proposal.id}/reject")
    assert response.status_code == 200
    body = response.json()
    assert body["proposal"]["status"] == "rejected" and body["note"] is None
    assert await _note_row(db, users["admin"].id, paper.id) is None  # nothing written
    # idempotent
    assert (await client.post(f"{BASE}/proposals/{proposal.id}/reject")).status_code == 200
    # a rejected proposal cannot be confirmed
    assert (
        await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    ).status_code == 409

    confirmed = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
        client_message_id="p-confirm",
    )
    assert (
        await client.post(f"{BASE}/proposals/{confirmed.id}/confirm", json={})
    ).status_code == 200
    assert (await client.post(f"{BASE}/proposals/{confirmed.id}/reject")).status_code == 409


# --- review round: rule 6 (F1), stale turns (F2), concurrency (F3), misc ----------------------

REAL_PAPER_TITLE = "chat real-db test paper"


def _db_url() -> str:
    import os

    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def real_db(api_app: FastAPI) -> Any:
    """No ``get_session`` override: requests get real pooled sessions with their own transactions
    (needed for the pool check and the locking races). Rows are created through the app's own
    sessionmaker and cleaned up afterwards."""
    sm = api_app.state.sessionmaker
    async with sm.begin() as session:
        session.add(
            User(
                id=TEST_USER.id,
                email=TEST_USER.email,
                password_hash="not-a-real-hash",
                name=TEST_USER.name,
                role=TEST_USER.role,
            )
        )
    yield sm
    from sqlalchemy import delete as sa_delete

    from paperz.models.chat import ChatConversation, ChatMessage, ChatProposal, ChatToolCall
    from paperz.models.users import UserPaperState

    async with sm.begin() as session:
        await session.execute(sa_delete(ChatProposal))
        await session.execute(sa_delete(ChatToolCall))
        await session.execute(sa_delete(ChatMessage))
        await session.execute(sa_delete(ChatConversation))
        await session.execute(
            sa_delete(UserPaperState).where(UserPaperState.user_id == TEST_USER.id)
        )
        await session.execute(sa_delete(Paper).where(Paper.title == REAL_PAPER_TITLE))
        await session.execute(sa_delete(User).where(User.id == TEST_USER.id))


@pytest.fixture
def real_overrides(api_app: FastAPI, real_db: Any) -> Any:
    """current_user + chat store/harness on the real sessionmaker (no get_session override)."""
    store = PgChatStore(real_db)
    harness = FakeChatHarness(store, reply=REPLY, cost_usd=0.002)
    api_app.dependency_overrides[current_user] = lambda: TEST_USER
    api_app.dependency_overrides[get_chat_store] = lambda: store
    api_app.dependency_overrides[get_chat_harness] = lambda: harness
    yield store, harness
    api_app.dependency_overrides.pop(current_user, None)
    api_app.dependency_overrides.pop(get_chat_store, None)
    api_app.dependency_overrides.pop(get_chat_harness, None)


async def _real_paper(real_db: Any, *, in_library: bool = True) -> UUID:
    paper = Paper(title=REAL_PAPER_TITLE, status=PaperStatus.READY, in_library=in_library)
    async with real_db.begin() as session:
        session.add(paper)
        await session.flush()
        return paper.id


async def test_f1_no_request_session_open_while_frames_stream(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """Rule 6: while a held turn streams, no pooled connection is checked out — neither for
    POST .../messages (paper scope: the request session really queries the paper) nor for the
    re-attach GET /chat/turns/{id}/events (its ownership query)."""
    store, _harness = real_overrides
    hold = asyncio.Event()
    harness = FakeChatHarness(store, reply=REPLY, hold=hold)
    api_app.dependency_overrides[get_chat_harness] = lambda: harness
    paper_id = await _real_paper(real_db)
    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    samples: list[int] = []

    def sample_pool(frames: Any, _comments: Any) -> None:
        if frames:  # the stream is open and frames flow: sample the pool now
            samples.append(api_app.state.engine.pool.checkedout())

    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation.id}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 2,
        timeout_s=10,
        while_streaming=sample_pool,
    )
    assert status == 200 and frames[1].event == "text.delta"
    # the turn is held mid-stream: the request session was closed, nothing holds a connection
    assert samples and all(v == 0 for v in samples)
    turn_id = frames[0].data["turn_id"]
    # the re-attach stream: same rule
    samples2: list[int] = []

    def sample_pool2(frames: Any, _comments: Any) -> None:
        if frames:
            samples2.append(api_app.state.engine.pool.checkedout())

    status2, frames2, _ = await _drive(
        api_app,
        method="GET",
        path=f"{BASE}/turns/{turn_id}/events",
        query_string=b"after_seq=0",
        until=lambda frames, _c: len(frames) >= 1,
        timeout_s=10,
        while_streaming=sample_pool2,
    )
    assert status2 == 200 and frames2[0].event == "turn.started"
    assert samples2 and all(v == 0 for v in samples2)
    # release and let the turn finish
    hold.set()
    await asyncio.wait_for(harness.tasks[UUID(turn_id)], timeout=5)
    turns = await store.transcript(conversation.id)
    assert turns and turns[0].status is TurnStatus.COMPLETED


async def test_f2_is_turn_stale_frozen_clock() -> None:
    from paperz.api.chat import STALE_TURN_GRACE_S, is_turn_stale
    from paperz.contracts.chat import BUDGETS

    created = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)
    budget = BUDGETS[ChatScope.PAPER].max_turn_seconds + STALE_TURN_GRACE_S
    now = created + timedelta(seconds=budget - 1)
    assert (
        is_turn_stale(ChatScope.PAPER, created, now=now) is False
    )  # younger: another process may own it
    now = created + timedelta(seconds=budget)
    assert is_turn_stale(ChatScope.PAPER, created, now=now) is True
    assert (
        is_turn_stale(ChatScope.LIBRARY, created, now=created + timedelta(seconds=budget)) is True
    )


async def _release_and_wait(
    hold: asyncio.Event, harness: Any, turn_id: Any, store: Any, conversation_id: Any
) -> Any:
    """Release a held turn and await its task (so the test's teardown never races the background
    task on the shared test connection), then read the transcript once."""
    hold.set()
    task = harness.tasks.get(UUID(turn_id) if isinstance(turn_id, str) else turn_id)
    if task is not None:
        await asyncio.wait_for(task, timeout=5)
    turns = await store.transcript(conversation_id)
    assert turns, "held turn did not finish"
    return turns[0]


async def _age_turn(db: AsyncSession, turn_id: UUID, seconds: int) -> None:
    from sqlalchemy import text

    await db.execute(
        text(
            "UPDATE chat_messages SET created_at = now() - (:s || ' seconds')::interval "
            "WHERE turn_id = :t AND role = 'assistant'"
        ),
        {"s": str(seconds), "t": turn_id},
    )
    await db.commit()


async def test_f2_stale_running_turn_is_finalized_as_failed(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    """A running turn not in this process and older than the budget + grace is finalized as
    ``failed`` (partial text kept) in detail, re-attach and cancel; a young one is left alone."""
    as_user(users["admin"])
    harness_factory(reply=REPLY)  # no hold: nothing local
    conversation = await _create(client)
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="Ratio?",
        client_message_id="stale-1",
    )
    await chat_store.save_partial(turn_id=turn.turn_id, content_md="partial answer")
    await _age_turn(db, turn.turn_id, 300)  # budget is 180 s + 60 s grace

    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert detail["running_turn_id"] is None
    assistant = next(m for m in detail["messages"] if m["role"] == "assistant")
    assert assistant["status"] == "failed"
    assert assistant["content_md"] == "partial answer"  # partial text kept

    response = await client.get(f"{BASE}/turns/{turn.turn_id}/events", params={"after_seq": 0})
    frames, _ = parse_sse(response.text)
    assert len(frames) == 1 and frames[0].event == "turn.done"
    assert frames[0].data["status"] == "failed"

    assert (await client.post(f"{BASE}/turns/{turn.turn_id}/cancel")).status_code == 202


async def test_f2_young_running_turn_is_not_finalized(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    harness_factory(reply=REPLY)  # attach() returns None for this turn: not local
    conversation = await _create(client)
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="Ratio?",
        client_message_id="young-1",
    )
    # not stale: re-attach answers the stored running state, cancel marks it (202), detail keeps it
    response = await client.get(f"{BASE}/turns/{turn.turn_id}/events")
    frames, _ = parse_sse(response.text)
    assert frames[-1].event == "turn.done" and frames[-1].data["status"] == "running"
    assert (await client.post(f"{BASE}/turns/{turn.turn_id}/cancel")).status_code == 202
    assert await chat_store.cancel_requested(turn.turn_id) is True
    detail = (await client.get(f"{BASE}/conversations/{conversation['id']}")).json()
    assert detail["running_turn_id"] == str(turn.turn_id)
    assert detail["messages"][1]["status"] == "running"


async def test_f2_sweep_stale_turns_on_harness_build(
    db: AsyncSession,
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    from paperz.api.chat import sweep_stale_turns

    harness = harness_factory(reply=REPLY)
    user_id = TEST_USER.id
    conversation = await chat_store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    old = await chat_store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="old", client_message_id="s-1"
    )
    young = await chat_store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="young", client_message_id="s-2"
    )
    await _age_turn(db, old.turn_id, 300)

    connection = await db.connection()
    sm = async_sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    finalized = await sweep_stale_turns(sm, harness)
    assert finalized == 1
    assert await chat_store.cancel_requested(old.turn_id) is False
    # the stale one is finished (failed), the young one still running
    async with sm() as session:
        from sqlalchemy import select

        from paperz.models.chat import ChatMessage

        statuses = dict(
            (await session.execute(select(ChatMessage.turn_id, ChatMessage.status))).all()
        )
    assert statuses[old.turn_id] is TurnStatus.FAILED
    assert statuses[young.turn_id] is TurnStatus.RUNNING


async def test_f6_stop_on_a_finished_turn_is_202(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    as_user(users["admin"])
    conversation = await _create(client)
    response = await _send(client, conversation["id"])
    frames, _ = parse_sse(response.text)
    assert frames[-1].event == "turn.done" and frames[-1].data["status"] == "completed"
    turn_id = frames[0].data["turn_id"]
    # the caller's own finished turn: Stop is a 202 no-op, not a 404
    assert (await client.post(f"{BASE}/turns/{turn_id}/cancel")).status_code == 202


async def test_send_message_409_when_the_paper_left_the_library(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_harness: FakeChatHarness,
) -> None:
    from sqlalchemy import update

    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    await db.execute(update(Paper).where(Paper.id == paper.id).values(in_library=False))
    await db.commit()
    response = await _send(client, conversation["id"], client_message_id="gone-1-abcdef")
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"


async def test_confirm_409_when_the_paper_left_the_library(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
) -> None:
    from sqlalchemy import update

    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    proposal = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
    )
    await db.execute(update(Paper).where(Paper.id == paper.id).values(in_library=False))
    await db.commit()
    response = await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"


async def test_delete_with_a_running_turn_in_process(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    hold = asyncio.Event()
    harness = harness_factory(reply=REPLY, hold=hold)
    conversation = await _create(client)
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation['id']}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 1,
        timeout_s=10,
    )
    assert status == 200
    turn_id = frames[0].data["turn_id"]
    response = await client.delete(f"{BASE}/conversations/{conversation['id']}")
    assert response.status_code == 204
    assert UUID(turn_id) in harness.cancelled  # the local turn was cancelled, not just flagged
    # the cancelled turn's finish_turn on the deleted conversation is a harmless no-op
    hold.set()
    await asyncio.wait_for(harness.tasks[UUID(turn_id)], timeout=5)
    assert (await client.get(f"{BASE}/conversations/{conversation['id']}")).status_code == 404


async def test_delete_with_a_running_turn_in_another_process(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    harness_factory(reply=REPLY)  # a harness that does not know the turn: not local
    conversation = await _create(client)
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="Ratio?",
        client_message_id="del-1",
    )
    # record the store's cancel flag calls: the delete must set it before the cascade
    cancel_calls: list[Any] = []
    original_request_cancel = chat_store.request_cancel

    async def recording_request_cancel(turn_id: Any, *, user_id: Any) -> Any:
        result = await original_request_cancel(turn_id, user_id=user_id)
        cancel_calls.append((turn_id, result))
        return result

    chat_store.request_cancel = recording_request_cancel  # instance attribute: not bound
    assert (await client.delete(f"{BASE}/conversations/{conversation['id']}")).status_code == 204
    assert cancel_calls == [(turn.turn_id, True)]  # the running turn was flagged for cancel
    assert (await client.get(f"{BASE}/conversations/{conversation['id']}")).status_code == 404


async def test_double_confirm_is_idempotent_under_concurrency(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """Two confirms racing on separate connections: the proposal row lock serializes them; the
    note is written once, both answer 200 (the second sees CONFIRMED)."""
    store, _harness = real_overrides
    paper_id = await _real_paper(real_db)
    async with real_db.begin() as session:
        from paperz.models.users import UserPaperState

        session.add(UserPaperState(user_id=TEST_USER.id, paper_id=paper_id, note_md="original"))
    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=TEST_USER.id,
        content="note this",
        client_message_id="dc-1",
    )
    proposal = await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=TEST_USER.id,
        paper_id=paper_id,
        mode=ProposalMode.APPEND,
        text="Masking ratio: 15%.",
    )
    responses = await asyncio.gather(
        client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={}),
        client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={}),
    )
    assert [r.status_code for r in responses] == [200, 200]
    notes = {r.json()["note"]["note_md"] for r in responses}
    # APPEND on the existing note: applied exactly once ("original\n\nappended"), not twice
    assert notes == {"original\n\nMasking ratio: 15%."}
    async with real_db() as session:
        from sqlalchemy import select

        from paperz.models.users import UserPaperState

        row = (
            await session.execute(
                select(UserPaperState).where(
                    UserPaperState.user_id == TEST_USER.id, UserPaperState.paper_id == paper_id
                )
            )
        ).scalar_one()
    assert row.note_md == "original\n\nMasking ratio: 15%."


async def test_confirm_vs_concurrent_note_edit_is_409(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """A note edited while a confirm is in flight: the confirm locks the note row, sees the new
    updated_at and answers 409 with the current note — it never overwrites it."""
    from sqlalchemy import text as sa_text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    store, _harness = real_overrides
    paper_id = await _real_paper(real_db)
    # the note exists first (snapshot = its updated_at)
    async with real_db.begin() as session:
        from paperz.models.users import UserPaperState

        session.add(UserPaperState(user_id=TEST_USER.id, paper_id=paper_id, note_md="original"))
    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=TEST_USER.id,
        content="note this",
        client_message_id="race-note",
    )
    proposal = await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=TEST_USER.id,
        paper_id=paper_id,
        mode=ProposalMode.APPEND,
        text="appended",
    )
    # a second connection locks the note row and holds it while the confirm runs
    engine2 = create_async_engine(_db_url(), poolclass=NullPool)
    try:
        async with engine2.connect() as conn2:
            txn = await conn2.begin()
            await conn2.execute(
                sa_text(
                    "SELECT 1 FROM user_paper_state WHERE user_id = :u AND paper_id = :p FOR UPDATE"
                ),
                {"u": TEST_USER.id, "p": paper_id},
            )
            confirm_task = asyncio.create_task(
                client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
            )
            await asyncio.sleep(0.3)  # let the request reach the row lock
            await conn2.execute(
                sa_text(
                    "UPDATE user_paper_state SET note_md = 'edited meanwhile', updated_at = now() "
                    "WHERE user_id = :u AND paper_id = :p"
                ),
                {"u": TEST_USER.id, "p": paper_id},
            )
            await txn.commit()
            response = await confirm_task
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["error"] == "note_changed_since_proposal"
        assert detail["note"]["note_md"] == "edited meanwhile"
        # the note was not overwritten
        async with real_db() as session:
            from sqlalchemy import select

            from paperz.models.users import UserPaperState

            row = (
                await session.execute(
                    select(UserPaperState.note_md).where(
                        UserPaperState.user_id == TEST_USER.id,
                        UserPaperState.paper_id == paper_id,
                    )
                )
            ).scalar_one()
        assert row == "edited meanwhile"
    finally:
        await engine2.dispose()


async def test_confirm_vs_reject_racing(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """Confirm and reject racing: the proposal lock serializes them — one wins, the other 409s,
    and the note is written only if the confirm won."""
    from sqlalchemy import select

    store, _harness = real_overrides
    paper_id = await _real_paper(real_db)
    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=TEST_USER.id,
        content="note this",
        client_message_id="cr-1",
    )
    proposal = await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=TEST_USER.id,
        paper_id=paper_id,
        mode=ProposalMode.REPLACE,
        text="proposed",
    )
    confirm, reject = await asyncio.gather(
        client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={}),
        client.post(f"{BASE}/proposals/{proposal.id}/reject"),
    )
    codes = sorted((confirm.status_code, reject.status_code))
    assert codes == [200, 409]
    async with real_db() as session:
        from paperz.models.chat import ChatProposal
        from paperz.models.users import UserPaperState

        status = (
            await session.execute(select(ChatProposal.status).where(ChatProposal.id == proposal.id))
        ).scalar_one()
        note = (
            await session.execute(
                select(UserPaperState.note_md).where(
                    UserPaperState.user_id == TEST_USER.id, UserPaperState.paper_id == paper_id
                )
            )
        ).scalar_one_or_none()
    if confirm.status_code == 200:
        assert status is ProposalStatus.CONFIRMED and note == "proposed"
    else:
        assert status is ProposalStatus.REJECTED and note is None


async def test_forged_cursor_is_422_not_500(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_harness: FakeChatHarness,
) -> None:
    import base64 as b64

    as_user(users["admin"])
    for timestamp in ("9999-12-31T23:59:59-14:00", "2026-01-01T00:00:00"):  # far-future tz / naive
        cursor = (
            b64.urlsafe_b64encode(json.dumps({"k": [timestamp, str(uuid.uuid4())]}).encode())
            .decode()
            .rstrip("=")
        )
        response = await client.get(f"{BASE}/conversations", params={"cursor": cursor})
        assert response.status_code == 422, timestamp


async def test_list_preview_while_a_turn_runs_shows_the_user_message(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    as_user(users["admin"])
    hold = asyncio.Event()
    harness = harness_factory(reply=REPLY, hold=hold)
    conversation = await _create(client)
    body = json.dumps(
        {"content": "What is the masking ratio?", "client_message_id": uuid.uuid4().hex[:12]}
    ).encode()
    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation['id']}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 1,
        timeout_s=10,
    )
    assert status == 200
    items = (await client.get(f"{BASE}/conversations")).json()["items"]
    item = next(i for i in items if i["id"] == conversation["id"])
    # the assistant row is still empty: the preview is the user's message
    assert item["last_message_preview"] == "What is the masking ratio?"
    await _release_and_wait(
        hold, harness, frames[0].data["turn_id"], chat_store, conversation["id"]
    )


async def test_stored_state_turn_done_carries_steps_and_tool_calls(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
    harness_factory: Callable[..., FakeChatHarness],
) -> None:
    from paperz.contracts.chat import StepRecord, ToolCallRecord, TurnOutcome

    as_user(users["admin"])
    harness_factory(reply=REPLY)
    conversation = await _create(client)
    turn = await chat_store.begin_turn(
        conversation_id=UUID(conversation["id"]),
        user_id=users["admin"].id,
        content="Q",
        client_message_id="steps-1",
    )
    await chat_store.record_step(
        turn_id=turn.turn_id,
        step=StepRecord(
            step=1,
            text="thinking",
            input_tokens=10,
            output_tokens=5,
            cost_usd=0.001,
            tool_calls=[
                ToolCallRecord(
                    call_id="c1", tool_name="search_library", arguments={"query": "x"}, result={}
                )
            ],
        ),
    )
    await chat_store.record_step(turn_id=turn.turn_id, step=StepRecord(step=2, text="answer"))
    await chat_store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(
            status=TurnStatus.COMPLETED, content_md="answer", cost_usd=0.002, steps=2, tool_calls=1
        ),
    )
    harness_factory(reply=REPLY)  # a fresh harness: the turn is not local
    response = await client.get(f"{BASE}/turns/{turn.turn_id}/events", params={"after_seq": 3})
    frames, _ = parse_sse(response.text)
    assert len(frames) == 1 and frames[0].event == "turn.done" and frames[0].id == "4"
    assert frames[0].data["steps"] == 2 and frames[0].data["tool_calls"] == 1
    assert frames[0].data["status"] == "completed"


# --- re-check round: rule-6 coverage, note-lock, harness build, deadlock mapping ---------------


async def test_put_notes_takes_the_note_pair_advisory_lock(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """PUT /papers/{id}/notes takes the same note-pair advisory lock as the chat confirm, so a
    note write cannot slip in between the confirm's locks: while another transaction holds the
    lock, the PUT blocks (and succeeds once released)."""
    from sqlalchemy import text as sa_text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    _store, _harness = real_overrides
    paper_id = await _real_paper(real_db)
    engine2 = create_async_engine(_db_url(), poolclass=NullPool)
    try:
        async with engine2.connect() as conn2:
            txn = await conn2.begin()
            await conn2.execute(
                sa_text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                {"k": f"note:{TEST_USER.id}:{paper_id}"},
            )
            put_task = asyncio.create_task(
                client.put(f"/api/v1/papers/{paper_id}/notes", json={"note_md": "from PUT"})
            )
            await asyncio.sleep(0.3)
            assert not put_task.done()  # blocked on the advisory lock
            await txn.rollback()  # release it
            response = await asyncio.wait_for(put_task, timeout=5)
            assert response.status_code == 200
            assert response.json()["note_md"] == "from PUT"
    finally:
        await engine2.dispose()


async def test_integrity_error_409_carries_the_current_note(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The insert-path IntegrityError answers the same 409 body shape as the snapshot 409:
    {"detail": {"error": "note_changed_since_proposal", "note": {...}}}."""
    from sqlalchemy.exc import IntegrityError

    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    proposal = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
    )

    async def raising_upsert(*args: Any, **kwargs: Any) -> Any:
        raise IntegrityError("INSERT INTO user_paper_state ...", {}, Exception("duplicate key"))

    monkeypatch.setattr("paperz.api.chat.notes_service.upsert_note", raising_upsert)
    response = await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["error"] == "note_changed_since_proposal"
    assert detail["note"] == {"note_md": None, "updated_at": None}


async def test_deadlock_during_confirm_locks_is_409(
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    db: AsyncSession,
    chat_store: Any,
    chat_harness: FakeChatHarness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deadlock error while taking the confirm's locks is mapped to 409 'try again', not a 500."""
    from sqlalchemy.exc import OperationalError

    as_user(users["admin"])
    paper = await _paper(db)
    conversation = await _create(client, scope="paper", paper_id=paper.id)
    proposal = await _proposal(
        chat_store,
        user_id=users["admin"].id,
        paper_id=paper.id,
        conversation_id=UUID(conversation["id"]),
    )

    async def raising_lock(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("SELECT ...", {}, Exception("deadlock detected"))

    monkeypatch.setattr("paperz.chat.queries.lock_note_pair", raising_lock)
    response = await client.post(f"{BASE}/proposals/{proposal.id}/confirm", json={})
    assert response.status_code == 409
    assert response.json()["detail"] == "try again"


async def test_detail_does_not_build_the_harness(
    api_app: FastAPI,
    client: httpx.AsyncClient,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    chat_store: Any,
) -> None:
    """GET /chat/conversations/{id} works without building the harness (no LLM client, no registry,
    no sweep): app.state.chat_harness stays unset."""
    as_user(users["admin"])
    conversation = await _create(client)
    response = await client.get(f"{BASE}/conversations/{conversation['id']}")
    assert response.status_code == 200
    assert response.json()["conversation"]["id"] == conversation["id"]
    assert getattr(api_app.state, "chat_harness", None) is None


class _SlowCancelHarness(FakeChatHarness):
    """A harness whose cancel() blocks on an external event, to observe the route while it waits."""

    def __init__(self, *args: Any, cancel_gate: asyncio.Event, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._cancel_gate = cancel_gate

    async def cancel(self, turn_id: Any) -> None:
        await self._cancel_gate.wait()
        await super().cancel(turn_id)


async def test_no_open_session_while_waiting_on_cancel(
    api_app: FastAPI, client: httpx.AsyncClient, real_overrides: Any, real_db: Any
) -> None:
    """cancel waits on harness.cancel — the request's read transaction is released first, so no
    pooled connection is held while the route waits."""
    store, _harness = real_overrides
    hold = asyncio.Event()
    cancel_gate = asyncio.Event()
    harness = _SlowCancelHarness(store, reply=REPLY, hold=hold, cancel_gate=cancel_gate)
    api_app.dependency_overrides[get_chat_harness] = lambda: harness
    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.LIBRARY, paper_id=None
    )
    body = json.dumps({"content": "Ratio?", "client_message_id": uuid.uuid4().hex[:12]}).encode()
    status, frames, _ = await _drive(
        api_app,
        method="POST",
        path=f"{BASE}/conversations/{conversation.id}/messages",
        body=body,
        until=lambda frames, _c: len(frames) >= 1,
        timeout_s=10,
    )
    assert status == 200
    turn_id = frames[0].data["turn_id"]
    cancel_task = asyncio.create_task(client.post(f"{BASE}/turns/{turn_id}/cancel"))
    await asyncio.sleep(0.3)  # the route is now blocked inside harness.cancel
    assert not cancel_task.done()
    assert api_app.state.engine.pool.checkedout() == 0  # its read transaction was released
    cancel_gate.set()
    hold.set()
    response = await asyncio.wait_for(cancel_task, timeout=5)
    assert response.status_code == 202
    await asyncio.wait_for(harness.tasks[UUID(turn_id)], timeout=5)


async def test_sweep_runs_when_the_harness_is_first_built_by_the_real_dependency(
    api_app: FastAPI, client: httpx.AsyncClient, real_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stale-turn sweep inside the real get_chat_harness (not overridden): the C1/C2 factories
    are monkeypatched to return fakes, a stale running turn exists, and the first send_message
    builds the harness and sweeps it to failed."""
    from sqlalchemy import text as sa_text

    import paperz.chat.harness as harness_module
    import paperz.chat.tools as tools_module
    from paperz.contracts.fakes import FakeToolRegistry

    store = PgChatStore(real_db)
    harness = FakeChatHarness(store, reply=REPLY, cost_usd=0.002)
    monkeypatch.setattr(harness_module, "build_chat_harness", lambda **kwargs: harness)
    monkeypatch.setattr(tools_module, "build_tool_registry", lambda: FakeToolRegistry())
    api_app.dependency_overrides[current_user] = lambda: TEST_USER
    api_app.dependency_overrides[get_chat_store] = lambda: store
    # deliberately NOT overriding get_chat_harness: the real dependency runs

    stale_conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.LIBRARY, paper_id=None
    )
    stale_turn = await store.begin_turn(
        conversation_id=stale_conversation.id,
        user_id=TEST_USER.id,
        content="old",
        client_message_id="sweep-1",
    )
    async with real_db.begin() as session:
        await session.execute(
            sa_text(
                "UPDATE chat_messages SET created_at = now() - interval '300 seconds' "
                "WHERE turn_id = :t AND role = 'assistant'"
            ),
            {"t": stale_turn.turn_id},
        )

    conversation = await store.create_conversation(
        user_id=TEST_USER.id, scope=ChatScope.LIBRARY, paper_id=None
    )
    response = await client.post(
        f"{BASE}/conversations/{conversation.id}/messages",
        json={"content": "hi", "client_message_id": uuid.uuid4().hex[:12]},
    )
    assert response.status_code == 200
    assert api_app.state.chat_harness is harness  # built and cached by the real dependency


REPLY = "Fifteen percent of tokens."
BASE = "/api/v1/chat"
