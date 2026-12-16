"""The sprint-7 chat wired end to end: the real tool registry (``build_tool_registry``), the real
harness (``build_chat_harness``) and the real ``PgChatStore``, driven through the HTTP API, with
only the model faked (``FakeLlmClient`` scripted with ``script_chat``).

Marked ``db``. Nothing on the chat path is overridden: ``get_session``, ``get_chat_store`` and
``get_chat_harness`` run as in production and build everything from ``app.state``. The ``wiring``
fixture only (1) points ``app.state.sessionmaker`` at one test connection inside a transaction
rolled back after the test (``join_transaction_mode="create_savepoint"``, so the request sessions,
the store, the tools, the prompt repo and the stale-turn sweep all see the seeded rows), and
(2) sets ``app.state.llm_client`` - the attribute ``get_llm_client`` reads when
``get_chat_harness`` builds the harness - to the scripted fake. ``current_user`` is the shared
``authed`` override (``TEST_USER``).

httpx's ``ASGITransport`` buffers the whole SSE body, so each ``POST .../messages`` returns once
the turn has ended; the frames are parsed with ``test_api_chat.parse_sse``.
"""

import itertools
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness import Harness
from paperz.chat.store import PgChatStore
from paperz.contracts.chat import PASSAGE_MAX_CHARS, TOOL_RESULT_MAX_CHARS
from paperz.contracts.domain import LlmTask, SectionKind
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.llm import ChatToolCall, ChatTurnMessage, TextDelta, ToolCallRequest
from paperz.models.analysis import Chunk, PaperSection
from paperz.models.chat import ChatMessage
from paperz.models.users import User
from tests.test_api_chat import Frame, parse_sse
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_search_support import make_paper, refresh_chunk_tsv

pytestmark = pytest.mark.db

BASE = "/api/v1/chat"

CHUNK_TEXT = (
    "Pre-training setup. We mask 15% of the input tokens at random and train the model to "
    "predict the masked tokens from their context."
)
QUESTION = "What share of the input tokens does BERT mask?"
QUERY = "mask tokens"


@dataclass
class Wiring:
    sessionmaker: async_sessionmaker[AsyncSession]
    llm: FakeLlmClient


@pytest.fixture
async def wiring(api_app: FastAPI, authed: None) -> AsyncIterator[Wiring]:
    """The app's own chat wiring on a rolled-back test connection, with a scripted model."""
    production_sessionmaker = api_app.state.sessionmaker
    async with api_app.state.engine.connect() as connection:
        transaction = await connection.begin()
        sessionmaker = async_sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        llm = FakeLlmClient()
        api_app.state.sessionmaker = sessionmaker
        api_app.state.llm_client = llm  # what get_llm_client (hence get_chat_harness) returns
        try:
            async with sessionmaker.begin() as session:
                session.add(
                    User(
                        id=TEST_USER.id,
                        email=TEST_USER.email,
                        password_hash="not-a-real-hash",
                        name=TEST_USER.name,
                        role=TEST_USER.role,
                    )
                )
            yield Wiring(sessionmaker=sessionmaker, llm=llm)
        finally:
            # the harness was built lazily by the real get_chat_harness: close it while the test
            # connection is still open, then drop everything built on that connection
            harness = getattr(api_app.state, "chat_harness", None)
            if harness is not None:
                await harness.aclose()
            api_app.state.chat_harness = None
            api_app.state.chat_store = None
            api_app.state.llm_client = None
            api_app.state.sessionmaker = production_sessionmaker
            await transaction.rollback()


# --- helpers ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SeededPaper:
    id: UUID
    key: str


async def _seed_paper(sessionmaker: async_sessionmaker[AsyncSession]) -> SeededPaper:
    """A library paper with a citation key, one section and one chunk on page 4."""
    key = f"devlin2019bert{uuid.uuid4().hex[:6]}"  # citation keys are unique library-wide
    async with sessionmaker.begin() as session:
        paper = await make_paper(
            session, title="BERT: Pre-training of Deep Bidirectional Transformers"
        )
        paper.citation_key = key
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
        await session.flush()
        await refresh_chunk_tsv(session, paper.id)
        return SeededPaper(id=paper.id, key=key)


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> ToolCallRequest:
    return ToolCallRequest(
        ChatToolCall(call_id=call_id, name=name, arguments_json=json.dumps(arguments))
    )


async def _create_paper_conversation(client: httpx.AsyncClient, paper_id: UUID) -> dict[str, Any]:
    response = await client.post(
        f"{BASE}/conversations", json={"scope": "paper", "paper_id": str(paper_id)}
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


async def _send(client: httpx.AsyncClient, conversation_id: str, content: str) -> list[Frame]:
    """Send one message and read the turn's SSE frames to its end (``turn.done``)."""
    response = await client.post(
        f"{BASE}/conversations/{conversation_id}/messages",
        json={"content": content, "client_message_id": uuid.uuid4().hex[:12]},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    frames, _comments = parse_sse(response.text)
    errors = [f.data for f in frames if f.event == "turn.error"]
    assert frames and frames[-1].event == "turn.done", ([f.event for f in frames], errors)
    # seq 1, 2, 3, ... on the id line and in the data; the event line is data.type
    assert [f.id for f in frames] == [str(n) for n in range(1, len(frames) + 1)]
    for frame in frames:
        assert frame.data["seq"] == int(frame.id) and frame.data["type"] == frame.event
    return frames


async def _detail(client: httpx.AsyncClient, conversation_id: str) -> dict[str, Any]:
    response = await client.get(f"{BASE}/conversations/{conversation_id}")
    assert response.status_code == 200, response.text
    return cast(dict[str, Any], response.json())


def _assert_valid_role_sequence(messages: Sequence[ChatTurnMessage]) -> None:
    """What providers accept: the system message first, never a user message right after a tool
    message, and every tool message answering a call of the assistant message before it."""
    roles = [m.role for m in messages]
    assert roles[0] == "system", roles
    requested: set[str] = set()
    for previous, message in itertools.pairwise(messages):
        assert not (previous.role == "tool" and message.role == "user"), roles
        if message.role == "assistant":
            requested = {call.call_id for call in message.tool_calls}
        elif message.role == "tool":
            assert message.tool_call_id in requested, roles
        else:
            requested = set()


async def _turns_happened_earlier(
    sessionmaker: async_sessionmaker[AsyncSession], conversation_id: UUID
) -> None:
    """The test runs in one transaction, where ``now()`` is constant, so every message gets the
    same ``created_at``; in production each turn's ``begin_turn`` is its own transaction and a
    later turn's rows are later. Move the finished turns back a minute so the store sees the
    same order (``PgChatStore.transcript`` orders the turns by ``created_at``)."""
    async with sessionmaker.begin() as session:
        await session.execute(
            update(ChatMessage)
            .where(ChatMessage.conversation_id == conversation_id)
            .values(created_at=ChatMessage.created_at - timedelta(minutes=1))
        )


# --- tests -------------------------------------------------------------------------------


async def test_paper_turn_searches_then_answers_with_a_verified_citation(
    api_app: FastAPI, client: httpx.AsyncClient, wiring: Wiring
) -> None:
    paper = await _seed_paper(wiring.sessionmaker)
    citation = f"@{paper.key}, p. 4"
    answer = f"BERT masks 15% of the input tokens [{citation}]."
    wiring.llm.script_chat(
        [_call("call-search-1", "search_library", {"query": QUERY})],
        [TextDelta("BERT masks 15% of the input tokens "), TextDelta(f"[{citation}].")],
    )
    conversation = await _create_paper_conversation(client, paper.id)

    frames = await _send(client, conversation["id"], QUESTION)

    # the real dependencies built the real pieces (nothing on the chat path is a fake)
    assert isinstance(api_app.state.chat_harness, Harness)
    assert isinstance(api_app.state.chat_store, PgChatStore)
    assert [f.event for f in frames] == [
        "turn.started",
        "tool.started",
        "tool.finished",
        "text.delta",
        "text.delta",
        "citations",
        "turn.done",
    ]
    started, tool_started, tool_finished = (f.data for f in frames[:3])
    assert started["conversation_id"] == conversation["id"]
    turn_id = started["turn_id"]
    assert all(f.data["turn_id"] == turn_id for f in frames)
    assert tool_started["call_id"] == tool_finished["call_id"] == "call-search-1"
    assert tool_started["name"] == tool_finished["name"] == "search_library"
    assert tool_started["label"] == f"Searched your library for '{QUERY}'"
    assert tool_finished["is_error"] is False
    assert f"@{paper.key}" in tool_finished["summary"]
    assert "".join(f.data["text"] for f in frames if f.event == "text.delta") == answer
    expected_citations = {
        citation: {
            "citation_key": paper.key,
            "paper_id": str(paper.id),
            "page_from": 4,
            "page_to": 4,
            "status": "verified",
        }
    }
    assert frames[-2].data["citations"] == expected_citations
    done = frames[-1].data
    assert done["status"] == "completed"
    assert done["steps"] == 2 and done["tool_calls"] == 1
    assert done["cost_usd"] == pytest.approx(2 * wiring.llm.cost_per_call)

    # stored: the detail view has the answer, its citation and its tool activity
    detail = await _detail(client, conversation["id"])
    assert detail["running_turn_id"] is None
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    user_message, assistant = detail["messages"]
    assert user_message["content_md"] == QUESTION
    assert assistant["id"] == started["assistant_message_id"]
    assert assistant["turn_id"] == turn_id
    assert assistant["status"] == "completed"
    assert assistant["content_md"] == answer
    assert assistant["citations"] == expected_citations
    assert assistant["tool_activity"] == [
        {
            "call_id": "call-search-1",
            "name": "search_library",
            "label": tool_started["label"],
            "summary": tool_finished["summary"],
            "is_error": False,
            "duration_ms": tool_finished["duration_ms"],
        }
    ]
    assert detail["conversation"]["message_count"] == 2
    assert detail["conversation"]["total_cost_usd"] == pytest.approx(done["cost_usd"])

    # the answer's steps: the call with its arguments and the bounded result
    response = await client.get(f"{BASE}/messages/{assistant['id']}/steps")
    assert response.status_code == 200, response.text
    steps = response.json()
    assert steps["message_id"] == assistant["id"]
    [call] = steps["tool_calls"]
    assert call["step"] == 1 and call["call_id"] == "call-search-1"
    assert call["name"] == "search_library" and call["is_error"] is False
    assert call["arguments"] == {"query": QUERY}
    result = call["result"]
    assert len(json.dumps(result)) <= TOOL_RESULT_MAX_CHARS
    [passage] = result["passages"]
    assert passage["paper_id"] == str(paper.id) and passage["citation_key"] == paper.key
    assert (passage["page_from"], passage["page_to"]) == (4, 4)
    assert "mask 15%" in passage["text"] and len(passage["text"]) <= PASSAGE_MAX_CHARS

    # the model: step 1 got the chat tools for the scope paper, step 2 the search result
    assert len(wiring.llm.chat_calls) == 2
    first, second = wiring.llm.chat_calls
    assert first.task is LlmTask.CHAT and first.paper_id == paper.id
    assert first.tool_choice == "auto"
    assert {"search_library", "propose_note"} <= {tool.name for tool in first.tools}
    assert [m.role for m in first.messages] == ["system", "user"]
    assert f"citation key: @{paper.key}" in first.messages[0].content  # the paper header
    assert first.messages[1].content == QUESTION
    assert [m.role for m in second.messages] == ["system", "user", "assistant", "tool"]
    assert [c.call_id for c in second.messages[2].tool_calls] == ["call-search-1"]
    tool_message = second.messages[3]
    assert tool_message.tool_call_id == "call-search-1"
    assert tool_message.name == "search_library"
    assert json.loads(tool_message.content) == result  # what the model saw is what is stored


async def test_paper_turn_proposes_a_note_the_user_confirms(
    client: httpx.AsyncClient, wiring: Wiring
) -> None:
    paper = await _seed_paper(wiring.sessionmaker)
    response = await client.put(
        f"/api/v1/papers/{paper.id}/notes", json={"note_md": "My own note."}
    )
    assert response.status_code == 200, response.text
    note_text = "Masking ratio: 15% of the input tokens."
    wiring.llm.script_chat(
        [_call("call-note-1", "propose_note", {"text": note_text, "mode": "append"})],
        [TextDelta("I proposed adding this to your note; confirm it to save it.")],
    )
    conversation = await _create_paper_conversation(client, paper.id)

    frames = await _send(client, conversation["id"], "Note the masking ratio for me.")

    assert [f.event for f in frames] == [
        "turn.started",
        "tool.started",
        "proposal",
        "tool.finished",
        "text.delta",
        "citations",
        "turn.done",
    ]
    proposal = frames[2].data
    assert proposal["paper_id"] == str(paper.id)
    assert proposal["mode"] == "append" and proposal["text"] == note_text
    assert frames[3].data["call_id"] == "call-note-1" and frames[3].data["is_error"] is False
    done = frames[-1].data
    assert done["status"] == "completed" and done["steps"] == 2 and done["tool_calls"] == 1
    # the model was told the proposal awaits the user's confirmation
    tool_message = wiring.llm.chat_calls[1].messages[-1]
    assert tool_message.role == "tool" and tool_message.tool_call_id == "call-note-1"
    tool_content = json.loads(tool_message.content)
    assert tool_content["status"] == "awaiting_user_confirmation"
    assert tool_content["proposal_id"] == proposal["proposal_id"]

    # stored: the pending proposal and the tool activity; the note is not written yet
    detail = await _detail(client, conversation["id"])
    [pending] = detail["pending_proposals"]
    assert pending["id"] == proposal["proposal_id"] and pending["status"] == "pending"
    assert pending["paper"]["id"] == str(paper.id)
    assert pending["mode"] == "append" and pending["text"] == note_text
    activity = detail["messages"][1]["tool_activity"]
    assert [(a["name"], a["is_error"]) for a in activity] == [("propose_note", False)]
    response = await client.get(f"/api/v1/papers/{paper.id}/notes")
    assert response.status_code == 200 and response.json()["note_md"] == "My own note."

    # the user confirms: the text is appended to their note
    response = await client.post(f"{BASE}/proposals/{proposal['proposal_id']}/confirm", json={})
    assert response.status_code == 200, response.text
    decision = response.json()
    assert decision["proposal"]["status"] == "confirmed"
    expected = f"My own note.\n\n{note_text}"
    assert decision["note"]["note_md"] == expected
    response = await client.get(f"/api/v1/papers/{paper.id}/notes")
    assert response.status_code == 200, response.text
    assert response.json()["note_md"] == expected
    assert (await _detail(client, conversation["id"]))["pending_proposals"] == []


async def test_second_turn_sees_the_first_turn_with_its_tool_results_stubbed(
    client: httpx.AsyncClient, wiring: Wiring
) -> None:
    paper = await _seed_paper(wiring.sessionmaker)
    citation = f"@{paper.key}, p. 4"
    first_answer = f"BERT masks 15% of the input tokens [{citation}]."
    follow_up = "Is that the same ratio for every token?"
    second_answer = f"Yes: the 15% are drawn uniformly over the input tokens [{citation}]."
    wiring.llm.script_chat(
        [_call("call-search-1", "search_library", {"query": QUERY})],
        [TextDelta(first_answer)],
        [TextDelta(second_answer)],
    )
    conversation = await _create_paper_conversation(client, paper.id)
    first_frames = await _send(client, conversation["id"], QUESTION)
    assert first_frames[-1].data["status"] == "completed"
    await _turns_happened_earlier(wiring.sessionmaker, UUID(conversation["id"]))

    frames = await _send(client, conversation["id"], follow_up)

    assert [f.event for f in frames] == ["turn.started", "text.delta", "citations", "turn.done"]
    done = frames[-1].data
    assert done["status"] == "completed" and done["steps"] == 1 and done["tool_calls"] == 0
    # the first turn's stored evidence still verifies the page (the ledger spans the conversation)
    assert frames[-2].data["citations"][citation]["status"] == "verified"

    # the second turn's model request: the first turn verbatim, its tool result as a stub
    assert len(wiring.llm.chat_calls) == 3
    messages = wiring.llm.chat_calls[2].messages
    roles = [m.role for m in messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    _system, user1, calls, stub, answer1, user2 = messages
    assert user1.content == QUESTION
    assert [(c.call_id, c.name, json.loads(c.arguments_json)) for c in calls.tool_calls] == [
        ("call-search-1", "search_library", {"query": QUERY})
    ]
    assert stub.tool_call_id == "call-search-1" and stub.name == "search_library"
    full_result = wiring.llm.chat_calls[1].messages[-1].content  # what the first turn saw
    assert stub.content != full_result and len(stub.content) <= 300
    assert stub.content.startswith("[Earlier in this conversation, search_library")
    assert f"@{paper.key}" in stub.content and "mask 15%" not in stub.content
    assert answer1.content == first_answer and not answer1.tool_calls
    assert user2.content == follow_up
    for call in wiring.llm.chat_calls:
        _assert_valid_role_sequence(call.messages)

    detail = await _detail(client, conversation["id"])
    assert [(m["role"], m["content_md"]) for m in detail["messages"]] == [
        ("user", QUESTION),
        ("assistant", first_answer),
        ("user", follow_up),
        ("assistant", second_answer),
    ]
