"""The MCP server end to end (sprint 7, lane C5), on the test database: the tool registry
projected over MCP at ``/api/v1/mcp``, driven in-process — once with the SDK's own client, once
with raw JSON-RPC over ``httpx.ASGITransport`` — with the LLM faked for the query embedding.

Marked ``db``. The ``mcp_stack`` fixture runs the real app (its lifespan starts the SDK session
manager), points ``app.state.sessionmaker`` at one test connection inside a transaction rolled
back after the test (so the tools' own short sessions see the seeded rows, like
``test_chat_wiring``), seeds two users with personal API tokens, one library paper with a
section and a chunk, and a note per user, and sets ``app.state.llm_client`` to the fake.

Cases: 401 without/with a bad token and with a session cookie only; tools listed with read-only
annotations and the same flat schemas the chat uses, ``propose_note`` absent; ``search_library``
and ``get_my_notes`` called as two users (each sees only their own note); a domain error as an
``isError`` result; a direct ``propose_note`` call refused; the per-user rate limit; an
oversized body; a disallowed ``Host`` and ``Origin``.
"""

import asyncio
import contextlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker

from paperz.auth.secrets import encode_api_token, new_api_token
from paperz.auth.sessions import SESSION_COOKIE_NAME, create_session
from paperz.chat.tools import build_tool_registry
from paperz.contracts.chat import ToolSurface
from paperz.contracts.domain import SectionKind
from paperz.contracts.fakes import FakeLlmClient
from paperz.core.settings import Settings
from paperz.main import create_app
from paperz.mcp.server import PaperzMcpServer
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.users import ApiToken, User, UserPaperState
from tests.test_search_support import (
    make_annotation,
    make_artifact,
    make_paper,
    make_user,
    refresh_chunk_tsv,
)

pytestmark = pytest.mark.db

MCP_PATH = "/api/v1/mcp"
RATE_LIMIT = 5  # tool calls per minute in these tests (production: 120)

CHUNK_TEXT = (
    "Pre-training setup. We mask 15% of the input tokens at random and train the model to "
    "predict the masked tokens from their context."
)


def _mcp_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }


async def _rpc(
    http: httpx.AsyncClient,
    method: str,
    params: dict[str, Any],
    *,
    token: str | None,
    id: int = 1,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    headers = (
        _mcp_headers(token)
        if token is not None
        else {"Accept": "application/json, text/event-stream"}
    )
    headers.update(extra_headers or {})
    return await http.post(
        MCP_PATH,
        json={"jsonrpc": "2.0", "id": id, "method": method, "params": params},
        headers=headers,
    )


def _sse_payloads(response: httpx.Response) -> list[dict[str, Any]]:
    return [
        json.loads(line[len("data: ") :])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]


async def _rpc_result(
    http: httpx.AsyncClient,
    method: str,
    params: dict[str, Any],
    *,
    token: str,
    id: int = 1,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await _rpc(http, method, params, token=token, id=id, extra_headers=extra_headers)
    assert response.status_code == 200, response.text[:300]
    payloads = [p for p in _sse_payloads(response) if p.get("id") == id]
    assert payloads, response.text[:300]
    assert "result" in payloads[0], payloads[0]
    result: dict[str, Any] = payloads[0]["result"]
    return result


async def _call_tool(
    http: httpx.AsyncClient, name: str, arguments: dict[str, Any], *, token: str, id: int = 1
) -> dict[str, Any]:
    result = await _rpc_result(
        http, "tools/call", {"name": name, "arguments": arguments}, token=token, id=id
    )
    tool_result: dict[str, Any] = result
    return tool_result


def _tool_error(result: dict[str, Any]) -> dict[str, Any]:
    assert result["isError"] is True, result
    error: dict[str, Any] = result["structuredContent"]["error"]
    text = json.loads(result["content"][0]["text"])
    assert text == result["structuredContent"], "the JSON text and the structured content match"
    return error


@pytest.fixture
async def mcp_stack(tmp_path: Any) -> AsyncIterator[SimpleNamespace]:
    settings = Settings(env="test", blob_dir=tmp_path / "blobs", mcp_allowed_hosts=["test"])
    application = create_app(settings, mcp_rate_limit_per_minute=RATE_LIMIT)
    async with application.router.lifespan_context(application):
        production_sessionmaker = application.state.sessionmaker
        async with application.state.engine.connect() as connection:
            transaction = await connection.begin()
            sessionmaker = async_sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            application.state.sessionmaker = sessionmaker
            application.state.llm_client = FakeLlmClient()
            async with sessionmaker.begin() as session:
                alice = await make_user(session, "Alice")
                bob = await make_user(session, "Bob")
                alice_token = new_api_token()
                bob_token = new_api_token()
                session.add(
                    ApiToken(user_id=alice.id, hash=encode_api_token(alice_token), name="alice mcp")
                )
                session.add(
                    ApiToken(user_id=bob.id, hash=encode_api_token(bob_token), name="bob mcp")
                )
                paper = await make_paper(
                    session, title="BERT: Pre-training of Deep Bidirectional Transformers"
                )
                paper.citation_key = "devlin2019bert"
                section = PaperSection(
                    id=uuid.uuid4(),
                    paper_id=paper.id,
                    ordinal=0,
                    kind=SectionKind.METHODS,
                    heading="Pre-training BERT",
                    number="3.1",
                    text=CHUNK_TEXT,
                    page_from=4,
                    page_to=4,
                )
                session.add(section)
                await session.flush()
                session.add(
                    Chunk(
                        id=uuid.uuid4(),
                        paper_id=paper.id,
                        section_id=section.id,
                        ordinal=0,
                        text=CHUNK_TEXT,
                        page_from=4,
                        page_to=4,
                    )
                )
                session.add(
                    UserPaperState(
                        user_id=alice.id, paper_id=paper.id, note_md="Alice's note: masking ratio."
                    )
                )
                session.add(
                    UserPaperState(user_id=bob.id, paper_id=paper.id, note_md="Bob's note: tokens.")
                )
                artifact = await make_artifact(session, paper)
                await make_annotation(
                    session,
                    paper,
                    artifact,
                    alice,
                    page=3,
                    quote="masking is done at fifteen percent",
                )
                await make_annotation(
                    session,
                    paper,
                    artifact,
                    bob,
                    page=4,
                    quote="the masking ratio is fifteen percent",
                )
                await refresh_chunk_tsv(session, paper.id)
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                yield SimpleNamespace(
                    http=http,
                    app=application,
                    sessionmaker=sessionmaker,
                    alice=alice,
                    bob=bob,
                    alice_token=alice_token,
                    bob_token=bob_token,
                    paper=paper,
                )
            await transaction.rollback()
            application.state.sessionmaker = production_sessionmaker
            application.state.llm_client = None
            application.state.mcp_tool_registry = None


# --- authentication ---------------------------------------------------------------------------


async def test_mcp_requires_a_bearer_token(mcp_stack: SimpleNamespace) -> None:
    http = mcp_stack.http
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    # no Authorization header at all
    response = await http.post(
        MCP_PATH, json=body, headers={"Accept": "application/json, text/event-stream"}
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    # a non-Bearer scheme
    response = await _rpc(
        http, "tools/list", {}, token=None, extra_headers={"Authorization": "Basic abc"}
    )
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    # a malformed Bearer header
    response = await _rpc(
        http, "tools/list", {}, token=None, extra_headers={"Authorization": "Bearer"}
    )
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    # an unknown token
    response = await _rpc(
        http, "tools/list", {}, token="pz_not-a-real-token-value", extra_headers={"Host": "test"}
    )
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"


async def test_mcp_never_accepts_the_session_cookie(mcp_stack: SimpleNamespace) -> None:
    # A real, valid session cookie alone must not authenticate the MCP endpoint: only Bearer
    # tokens do (the REST routes keep accepting cookies). A wrapper falling back to cookies
    # would answer 200 here.
    async with mcp_stack.sessionmaker.begin() as session:
        raw_session = await create_session(session, mcp_stack.alice.id)
    response = await mcp_stack.http.post(
        MCP_PATH,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={
            "Accept": "application/json, text/event-stream",
            "Cookie": f"{SESSION_COOKIE_NAME}={raw_session}",
        },
    )
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    # the same cookie plus a valid Bearer token: the token authenticates (200)
    response = await _rpc(
        mcp_stack.http,
        "tools/list",
        {},
        token=mcp_stack.alice_token,
        extra_headers={"Cookie": f"{SESSION_COOKIE_NAME}={raw_session}"},
    )
    assert response.status_code == 200


async def test_token_of_a_deleted_user_gets_401(mcp_stack: SimpleNamespace) -> None:
    # Delete only the user: the api_tokens row goes with it (FK cascade), so the token lookup
    # finds no user and answers 401.
    async with mcp_stack.sessionmaker.begin() as session:
        await session.execute(delete(User).where(User.id == mcp_stack.bob.id))
    response = await _rpc(mcp_stack.http, "tools/list", {}, token=mcp_stack.bob_token)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


async def test_mcp_methods_and_trailing_slash(mcp_stack: SimpleNamespace) -> None:
    http = mcp_stack.http
    accept = {"Accept": "application/json, text/event-stream"}
    # every method without a token: 401 with WWW-Authenticate (auth runs before anything else)
    for method in ("GET", "DELETE", "POST"):
        response = await http.request(method, MCP_PATH, headers=accept)
        assert response.status_code == 401, method
        assert response.headers["www-authenticate"] == "Bearer"
    # with a token only POST is served (N5): GET/DELETE answer 405 Allow: POST — in stateless
    # mode a GET would otherwise open an SSE stream that never ends
    for method in ("GET", "DELETE"):
        response = await http.request(
            method, MCP_PATH, headers={**_mcp_headers(mcp_stack.alice_token)}
        )
        assert response.status_code == 405, method
        assert response.headers["allow"] == "POST"
    # the trailing-slash form of the mount path serves like the mount path itself
    response = await http.post(
        MCP_PATH + "/",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers=_mcp_headers(mcp_stack.alice_token),
    )
    assert response.status_code == 200
    payload = next(p for p in _sse_payloads(response) if p.get("id") == 1)
    assert payload["result"]["tools"]


# --- tools/list -------------------------------------------------------------------------------


def _assert_flat_schema(node: Any) -> None:
    if isinstance(node, dict):
        assert "$ref" not in node and "$defs" not in node and "definitions" not in node
        for value in node.values():
            _assert_flat_schema(value)
    elif isinstance(node, list):
        for item in node:
            _assert_flat_schema(item)


async def test_tools_list_projects_the_registry_read_only(mcp_stack: SimpleNamespace) -> None:
    result = await _rpc_result(mcp_stack.http, "tools/list", {}, token=mcp_stack.alice_token)
    tools = {tool["name"]: tool for tool in result["tools"]}
    registry = build_tool_registry()
    expected = {spec.name: spec for spec in registry.specs(ToolSurface.MCP)}
    assert set(tools) == set(expected), "one MCP tool per registry spec on the MCP surface"
    assert "propose_note" not in tools, "propose_note is chat-only"
    assert {
        "search_library",
        "get_paper",
        "get_outline",
        "read_paper",
        "get_references",
        "get_citing",
        "get_my_notes",
        "get_my_annotations",
    } <= set(tools)
    chat_tools = {tool.name: tool for tool in registry.chat_tools(ToolSurface.MCP)}
    for name, tool in tools.items():
        # the same flat input schema the chat sends
        assert tool["inputSchema"] == chat_tools[name].parameters
        _assert_flat_schema(tool["inputSchema"])
        assert tool["inputSchema"].get("type") == "object"
        assert tool["description"] == expected[name].description
        annotations = tool["annotations"]
        assert annotations == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }


async def test_sdk_client_initializes_lists_and_calls(mcp_stack: SimpleNamespace) -> None:
    """The official SDK client over an in-process ASGI transport: initialize, tools/list and one
    tools/call — proving the endpoint speaks Streamable HTTP, not just raw JSON-RPC."""
    import httpx2
    from mcp.client.session import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=mcp_stack.app),
        base_url="http://test",
        headers=_mcp_headers(mcp_stack.alice_token),
    )
    async with (
        streamable_http_client(f"http://test{MCP_PATH}", http_client=http) as (read, write),
        ClientSession(read, write) as session,
    ):
        init = await session.initialize()
        assert init.server_info.name == "paperz"
        tools = await session.list_tools()
        assert "search_library" in {t.name for t in tools.tools}
        assert "propose_note" not in {t.name for t in tools.tools}
        result = await session.call_tool("get_my_notes", {"paper": "devlin2019bert"})
        assert not result.is_error
        assert result.structured_content["note_md"] == "Alice's note: masking ratio."
    await http.aclose()


# --- tools/call -------------------------------------------------------------------------------


async def test_search_library_over_mcp(mcp_stack: SimpleNamespace) -> None:
    result = await _call_tool(
        mcp_stack.http, "search_library", {"query": "mask tokens"}, token=mcp_stack.alice_token
    )
    assert result["isError"] is not True
    content = result["structuredContent"]
    assert json.loads(result["content"][0]["text"]) == content
    assert content["passages"], "the seeded chunk matches"
    first = content["passages"][0]
    assert first["citation_key"] == "devlin2019bert"
    assert first["page_from"] == 4
    assert "mask 15%" in first["text"]


async def test_search_library_annotations_by_you_differs_per_user(
    mcp_stack: SimpleNamespace,
) -> None:
    """N7: search_library as two users — the shared annotations are found for both, but ``by_you``
    flips with the calling user (and never carries the other user's name)."""
    alice_result = await _call_tool(
        mcp_stack.http,
        "search_library",
        {"query": "masking fifteen percent"},
        token=mcp_stack.alice_token,
    )
    alice_hits = [
        p for p in alice_result["structuredContent"]["passages"] if p["kind"] == "annotation"
    ]
    assert {p["by_you"] for p in alice_hits} == {True, False}
    assert "Alice" not in json.dumps(alice_result) and "Bob" not in json.dumps(alice_result)
    bob_result = await _call_tool(
        mcp_stack.http,
        "search_library",
        {"query": "masking fifteen percent"},
        token=mcp_stack.bob_token,
        id=2,
    )
    bob_hits = [p for p in bob_result["structuredContent"]["passages"] if p["kind"] == "annotation"]
    assert {p["by_you"] for p in bob_hits} == {True, False}
    # the same two annotation passages, with by_you flipped between the two callers
    alice_map = {p["text"][:40]: p["by_you"] for p in alice_hits}
    bob_map = {p["text"][:40]: p["by_you"] for p in bob_hits}
    assert alice_map.keys() == bob_map.keys()
    assert all(alice_map[k] is not bob_map[k] for k in alice_map)


async def test_get_my_notes_as_two_users_sees_only_the_callers_note(
    mcp_stack: SimpleNamespace,
) -> None:
    alice_result = await _call_tool(
        mcp_stack.http, "get_my_notes", {"paper": "devlin2019bert"}, token=mcp_stack.alice_token
    )
    assert alice_result["structuredContent"]["note_md"] == "Alice's note: masking ratio."
    bob_result = await _call_tool(
        mcp_stack.http, "get_my_notes", {"paper": "devlin2019bert"}, token=mcp_stack.bob_token, id=2
    )
    assert bob_result["structuredContent"]["note_md"] == "Bob's note: tokens."
    # the identity comes from the token, not from the arguments: no argument can make alice read
    # bob's note
    again = await _call_tool(
        mcp_stack.http,
        "get_my_notes",
        {"paper": "devlin2019bert", "user_id": str(mcp_stack.bob.id)},
        token=mcp_stack.alice_token,
        id=3,
    )
    assert again["structuredContent"]["note_md"] == "Alice's note: masking ratio."


async def test_domain_error_comes_back_as_is_error(mcp_stack: SimpleNamespace) -> None:
    result = await _call_tool(
        mcp_stack.http, "get_my_notes", {"paper": "no-such-paper"}, token=mcp_stack.alice_token
    )
    error = _tool_error(result)
    assert error["code"] == "paper_not_found"
    assert error["message"] and error["hint"]


async def test_propose_note_is_refused_on_the_mcp_surface(mcp_stack: SimpleNamespace) -> None:
    result = await _call_tool(
        mcp_stack.http,
        "propose_note",
        {"paper": "devlin2019bert", "text": "write this down", "mode": "append"},
        token=mcp_stack.alice_token,
    )
    error = _tool_error(result)
    assert error["code"] == "unknown_tool"


async def test_read_paper_section_out_of_range_is_error_data(mcp_stack: SimpleNamespace) -> None:
    result = await _call_tool(
        mcp_stack.http,
        "read_paper",
        {"paper": "devlin2019bert", "pages": "900-901"},
        token=mcp_stack.alice_token,
    )
    error = _tool_error(result)
    assert error["code"] == "section_out_of_range"


# --- rate limit -------------------------------------------------------------------------------


async def test_per_user_rate_limit_returns_a_rate_limited_tool_error(
    mcp_stack: SimpleNamespace,
) -> None:
    # RATE_LIMIT calls are allowed, the next one is a rate_limited tool error, not a crash...
    for i in range(RATE_LIMIT):
        result = await _call_tool(
            mcp_stack.http,
            "get_my_notes",
            {"paper": "devlin2019bert"},
            token=mcp_stack.alice_token,
            id=i + 1,
        )
        assert result["isError"] is not True
    result = await _call_tool(
        mcp_stack.http,
        "get_my_notes",
        {"paper": "devlin2019bert"},
        token=mcp_stack.alice_token,
        id=100,
    )
    error = _tool_error(result)
    assert error["code"] == "rate_limited"
    # S2: whole, positive seconds — never "Retry in 0s"
    assert re.fullmatch(r"Retry in [1-9]\d*s, or slow down\.", error["hint"]), error["hint"]
    # ...and it is per user: bob's bucket is untouched
    result = await _call_tool(
        mcp_stack.http,
        "get_my_notes",
        {"paper": "devlin2019bert"},
        token=mcp_stack.bob_token,
        id=101,
    )
    assert result["isError"] is not True


async def test_infrastructure_error_outside_the_registry_is_a_scrubbed_tool_error(
    mcp_stack: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """N1: an exception while building the tool context (here the LLM client) is logged with its
    detail and answered as a generic ``tool_failed`` error — the exception text never reaches
    the client."""

    async def exploding_llm(self: PaperzMcpServer, request: Any) -> Any:
        raise RuntimeError("llm builder exploded: internal-detail-xyz")

    monkeypatch.setattr(PaperzMcpServer, "_llm", exploding_llm)
    with caplog.at_level(logging.ERROR, logger="paperz.mcp.server"):
        result = await _call_tool(
            mcp_stack.http, "get_my_notes", {"paper": "devlin2019bert"}, token=mcp_stack.alice_token
        )
    error = _tool_error(result)
    assert error["code"] == "tool_failed"
    assert "internal-detail-xyz" not in json.dumps(result), "the exception text is scrubbed"
    assert "internal-detail-xyz" in caplog.text, "the detail is logged server-side"


# --- transport security ---------------------------------------------------------------------


async def test_oversized_request_body_is_rejected(mcp_stack: SimpleNamespace) -> None:
    big = "x" * (5 * 1024 * 1024)
    response = await mcp_stack.http.post(
        MCP_PATH,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": big, "version": "0"},
            },
        },
        headers=_mcp_headers(mcp_stack.alice_token),
    )
    assert response.status_code == 413


async def test_disallowed_host_and_origin_are_rejected(mcp_stack: SimpleNamespace) -> None:
    # a Host that is not in the allowed list: 421 (DNS rebinding protection)
    response = await _rpc(
        mcp_stack.http,
        "tools/list",
        {},
        token=mcp_stack.alice_token,
        extra_headers={"Host": "evil.example.com"},
    )
    assert response.status_code == 421
    # an Origin that does not match an allowed host: 403
    response = await _rpc(
        mcp_stack.http,
        "tools/list",
        {},
        token=mcp_stack.alice_token,
        extra_headers={"Origin": "http://evil.example"},
    )
    assert response.status_code == 403
    # an Origin matching an allowed host passes
    response = await _rpc(
        mcp_stack.http,
        "tools/list",
        {},
        token=mcp_stack.alice_token,
        extra_headers={"Origin": "http://test"},
    )
    assert response.status_code == 200


async def test_wrong_content_type_is_rejected(mcp_stack: SimpleNamespace) -> None:
    response = await mcp_stack.http.post(
        MCP_PATH,
        content=b"not json",
        headers={**_mcp_headers(mcp_stack.alice_token), "Content-Type": "text/plain"},
    )
    assert response.status_code == 400


# --- lifespan ---------------------------------------------------------------------------------


async def _seed_token(sessionmaker: async_sessionmaker[Any]) -> str:
    async with sessionmaker.begin() as session:
        user = await make_user(session)
        token = new_api_token()
        session.add(ApiToken(user_id=user.id, hash=encode_api_token(token), name="mcp"))
    return token


async def test_app_starts_and_stops_cleanly_and_serves_after_startup(tmp_path: Any) -> None:
    """A fresh app: the lifespan (which runs the MCP session manager) starts, requests work,
    and shutdown is clean — a mounted sub-app's lifespan never runs, so paperz runs the manager
    itself."""
    settings = Settings(env="test", blob_dir=tmp_path / "blobs", mcp_allowed_hosts=["test"])
    application = create_app(settings)
    async with (
        application.router.lifespan_context(application),
        application.state.engine.connect() as connection,
    ):
        transaction = await connection.begin()
        sessionmaker = async_sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        application.state.sessionmaker = sessionmaker
        token = await _seed_token(sessionmaker)
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            result = await _rpc_result(http, "tools/list", {}, token=token)
            assert result["tools"]
        await transaction.rollback()
    # S1: shutdown ran the session manager task to completion, without error
    task = application.state.mcp_task
    assert task is not None
    assert task.done(), "the session manager task finished at shutdown"
    assert task.exception() is None


async def test_session_manager_startup_failure_fails_app_startup_promptly(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S1: if ``session_manager.run()`` raises before reporting started, the app's startup fails
    promptly with that error (it must not hang on the started event, and the hub/engine cleanup
    still runs). The crash is not logged a second time as a "crashed" manager: the app never
    started."""
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    @contextlib.asynccontextmanager
    async def failing_run(self: Any) -> AsyncIterator[None]:
        raise RuntimeError("mcp manager boom")
        yield

    monkeypatch.setattr(StreamableHTTPSessionManager, "run", failing_run)
    settings = Settings(env="test", blob_dir=tmp_path / "blobs", mcp_allowed_hosts=["test"])
    application = create_app(settings)

    async def enter_and_exit() -> None:
        async with application.router.lifespan_context(application):
            pass

    with (
        caplog.at_level(logging.ERROR, logger="paperz.main"),
        pytest.raises(RuntimeError, match="mcp manager boom"),
    ):
        await asyncio.wait_for(enter_and_exit(), timeout=10)
    assert "MCP session manager crashed" not in caplog.text, (
        "a manager that never started is not logged as crashed-after-start"
    )


async def test_session_manager_crash_after_start_is_logged_and_shutdown_stays_clean(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """S1: a session manager that dies after startup is logged (its done callback), and the app's
    shutdown still completes cleanly."""
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    real_run = StreamableHTTPSessionManager.run

    @contextlib.asynccontextmanager
    async def crashing_run(self: Any) -> AsyncIterator[None]:
        async with real_run(self):
            yield
        raise RuntimeError("mcp crashed after start")

    monkeypatch.setattr(StreamableHTTPSessionManager, "run", crashing_run)
    settings = Settings(env="test", blob_dir=tmp_path / "blobs", mcp_allowed_hosts=["test"])
    application = create_app(settings)
    with caplog.at_level(logging.ERROR, logger="paperz.main"):
        async with (
            application.router.lifespan_context(application),
            application.state.engine.connect() as connection,
        ):
            transaction = await connection.begin()
            sessionmaker = async_sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            application.state.sessionmaker = sessionmaker
            token = await _seed_token(sessionmaker)
            transport = httpx.ASGITransport(app=application)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                result = await _rpc_result(http, "tools/list", {}, token=token)
                assert result["tools"]
            await transaction.rollback()
    assert "mcp crashed after start" in caplog.text
    assert "MCP session manager crashed" in caplog.text
    task = application.state.mcp_task
    assert task is not None and task.done()
