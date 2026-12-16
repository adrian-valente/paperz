"""``PgChatStore`` tests against the worktree's migrated test database (``make test``), mirrored
on the fake.

Marked ``db``. Like ``test_llm_pg_repos.py`` the Postgres side uses a real sessionmaker (the store
runs its own committed transactions) and cleans the chat tables plus the rows it creates around
each test. The behavioural tests are parametrized over ``PgChatStore`` and
``InMemoryChatStore`` so the fake's mirror is enforced; the tests that need the real tables
(concurrency, row inspection, the note snapshot, the paper cascade) are Postgres-only.

Covered: ownership, the ``(conversation_id, client_message_id)`` idempotency (including the
``IntegrityError`` race fallback) with the title from the first user message, the transcript of
finished turns with their per-step text/usage and tool calls, ``finish_turn`` applying once with
an atomic cost roll-up (concurrent finishes lose nothing), the proposal's note snapshot, and the
cancel guards.
"""

import asyncio
import os
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Update, delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.chat.store import PgChatStore, build_chat_store
from paperz.contracts.chat import (
    ChatScope,
    CitationRecord,
    CitationStatus,
    Evidence,
    ProposalMode,
    ProposalStatus,
    StepRecord,
    ToolCallRecord,
    TurnOutcome,
    TurnStatus,
)
from paperz.contracts.domain import PaperStatus, UserRole
from paperz.contracts.fakes import InMemoryChatStore, conversation_title
from paperz.models.chat import ChatConversation, ChatMessage, ChatProposal, ChatToolCall
from paperz.models.papers import Paper
from paperz.models.users import User, UserPaperState

pytestmark = pytest.mark.db

USER_EMAIL = "chat-store@example.com"
OTHER_EMAIL = "chat-store-other@example.com"
PAPER_TITLE = "chat store test paper"


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg() -> Any:
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def clean() -> None:
        async with sessionmaker.begin() as session:
            await session.execute(delete(ChatProposal))
            await session.execute(delete(ChatToolCall))
            await session.execute(delete(ChatMessage))
            await session.execute(delete(ChatConversation))
            await session.execute(
                delete(UserPaperState).where(
                    UserPaperState.user_id.in_(
                        select(User.id).where(User.email.in_([USER_EMAIL, OTHER_EMAIL]))
                    )
                )
            )
            await session.execute(delete(Paper).where(Paper.title == PAPER_TITLE))
            await session.execute(delete(User).where(User.email.in_([USER_EMAIL, OTHER_EMAIL])))

    await clean()
    yield sessionmaker
    await clean()
    await engine.dispose()


@pytest.fixture(params=["pg", "mem"])
async def store_env(pg: async_sessionmaker[AsyncSession], request: Any) -> Any:
    """``(store, user_id, paper_id, pg)`` — the Postgres store on the real sessionmaker, or the
    in-memory fake with plain UUIDs (it needs no rows)."""
    if request.param == "pg":
        store: Any = build_chat_store(pg)
        assert isinstance(store, PgChatStore)  # protocol conformance is checked by mypy
        user_id = await _user(pg, USER_EMAIL)
        paper_id = await _paper(pg)
        yield store, user_id, paper_id, pg
    else:
        yield InMemoryChatStore(), uuid.uuid4(), uuid.uuid4(), None


async def _user(pg: async_sessionmaker[AsyncSession], email: str) -> UUID:
    async with pg.begin() as session:
        user = User(
            email=email,
            password_hash="not-a-real-hash",
            name=email,
            role=UserRole.MEMBER,
        )
        session.add(user)
        await session.flush()
        return user.id


async def _paper(pg: async_sessionmaker[AsyncSession], *, in_library: bool = True) -> UUID:
    async with pg.begin() as session:
        paper = Paper(title=PAPER_TITLE, status=PaperStatus.READY, in_library=in_library)
        session.add(paper)
        await session.flush()
        return paper.id


# --- behavioural, mirrored on the fake -----------------------------------------------------


async def test_create_and_get_conversation_with_ownership(store_env: Any) -> None:
    store, user_id, paper_id, _pg = store_env
    other = uuid.uuid4()
    library = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    scoped = await store.create_conversation(
        user_id=user_id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    assert library.title == "" and library.total_cost_usd == 0.0
    assert library.scope is ChatScope.LIBRARY and scoped.paper_id == paper_id
    got = await store.get_conversation(scoped.id, user_id=user_id)
    assert got is not None and got.id == scoped.id
    assert await store.get_conversation(scoped.id, user_id=other) is None
    assert await store.get_conversation(uuid.uuid4(), user_id=user_id) is None


async def test_begin_turn_is_idempotent_and_titles_the_conversation(store_env: Any) -> None:
    store, user_id, _paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    first = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="  Which of my papers use\nlow-rank RNNs?  ",
        client_message_id="client-1",
    )
    assert first.created and first.status is TurnStatus.RUNNING
    again = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="ignored",
        client_message_id="client-1",
    )
    assert not again.created and again.turn_id == first.turn_id
    assert again.user_message_id == first.user_message_id
    assert again.assistant_message_id == first.assistant_message_id
    titled = await store.get_conversation(conversation.id, user_id=user_id)
    assert titled is not None
    assert titled.title == "Which of my papers use low-rank RNNs?"
    assert titled.title == conversation_title("  Which of my papers use\nlow-rank RNNs?  ")
    # The title is set once: a later first-message of another turn does not rename it.
    other = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="Second question",
        client_message_id="client-2",
    )
    assert other.created
    retitled = await store.get_conversation(conversation.id, user_id=user_id)
    assert retitled is not None and retitled.title == titled.title


async def test_second_message_keeps_the_title_but_bumps_updated_at(store_env: Any) -> None:
    """The title comes from the first user message only, but every message bumps updated_at (the
    conversation moves to the top of the list) — mirrored on both stores."""
    store, user_id, _paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="First question",
        client_message_id="t-1",
    )
    first = await store.get_conversation(conversation.id, user_id=user_id)
    await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="Second question",
        client_message_id="t-2",
    )
    second = await store.get_conversation(conversation.id, user_id=user_id)
    assert first is not None and second is not None
    assert first.title == "First question" and second.title == "First question"
    assert second.updated_at > first.updated_at


async def test_late_step_and_partial_after_finish_are_noops(store_env: Any) -> None:
    """record_step / save_partial on a finished turn are no-ops (WHERE status = 'running') —
    mirrored on both stores."""
    store, user_id, _paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="Q", client_message_id="m-1"
    )
    await store.record_step(
        turn_id=turn.turn_id, step=StepRecord(step=1, text="only step", tool_calls=[])
    )
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(status=TurnStatus.COMPLETED, content_md="final answer", cost_usd=0.0),
    )
    # late calls after the finish: no effect
    await store.record_step(turn_id=turn.turn_id, step=StepRecord(step=2, text="late"))
    await store.save_partial(turn_id=turn.turn_id, content_md="late partial")
    turns = await store.transcript(conversation.id)
    assert len(turns) == 1
    assert turns[0].assistant_content == "final answer"
    assert [st.step for st in turns[0].steps] == [1]
    assert turns[0].steps[0].text == "only step"


async def test_record_step_save_partial_transcript_and_finish(store_env: Any) -> None:
    store, user_id, paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user_id,
        content="Ratio?",
        client_message_id="m-1",
    )
    assert await store.transcript(conversation.id) == []  # running: not in the transcript

    evidence = [
        Evidence(
            paper_id=paper_id,
            citation_key="devlin2019bert",
            page_from=4,
            page_to=4,
            kind="passage",
        )
    ]
    # step 1: one tool call; step 2: text only (no calls) — both must be stored.
    await store.record_step(
        turn_id=turn.turn_id,
        step=StepRecord(
            step=1,
            tool_calls=[
                ToolCallRecord(
                    call_id="call-1",
                    tool_name="read_paper",
                    arguments={"paper": "devlin2019bert", "pages": "4-6"},
                    result={"text": "..."},
                    evidence=evidence,
                    label="Read pp. 4-6",
                    summary="pp. 4-6",
                    duration_ms=87,
                )
            ],
            input_tokens=1000,
            output_tokens=50,
            cost_usd=0.001,
        ),
    )
    await store.record_step(
        turn_id=turn.turn_id,
        step=StepRecord(
            step=2, text="Fifteen percent.", input_tokens=200, output_tokens=30, cost_usd=0.001
        ),
    )
    await store.save_partial(turn_id=turn.turn_id, content_md="Fifteen")
    await store.save_partial(turn_id=turn.turn_id, content_md="Fifteen percent.")

    citations = {
        "@devlin2019bert, p. 4": CitationRecord(
            citation_key="devlin2019bert",
            paper_id=paper_id,
            page_from=4,
            page_to=4,
            status=CitationStatus.VERIFIED,
        )
    }
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(
            status=TurnStatus.COMPLETED,
            content_md="Fifteen percent.",
            citations=citations,
            input_tokens=1200,
            output_tokens=80,
            cost_usd=0.002,
            model="mistral/mistral-large-4",
            prompt_version="chat-1",
            steps=2,
            tool_calls=1,
        ),
    )

    turns = await store.transcript(conversation.id)
    assert len(turns) == 1
    finished = turns[0]
    assert finished.turn_id == turn.turn_id
    assert finished.user_content == "Ratio?"
    assert finished.assistant_content == "Fifteen percent."
    assert finished.status is TurnStatus.COMPLETED
    # both steps are in the transcript, with their text/usage; the tool call is joined to step 1
    assert [s.step for s in finished.steps] == [1, 2]
    assert finished.steps[0].text == "" and finished.steps[0].input_tokens == 1000
    assert len(finished.steps[0].tool_calls) == 1
    call = finished.steps[0].tool_calls[0]
    assert call.call_id == "call-1" and call.tool_name == "read_paper"
    assert call.arguments == {"paper": "devlin2019bert", "pages": "4-6"}
    assert call.result == {"text": "..."}
    assert call.evidence == evidence
    assert call.label == "Read pp. 4-6" and call.summary == "pp. 4-6"
    assert call.duration_ms == 87 and not call.is_error
    assert finished.steps[1].text == "Fifteen percent."
    assert finished.steps[1].output_tokens == 30 and finished.steps[1].cost_usd == pytest.approx(
        0.001
    )
    assert finished.steps[1].tool_calls == []

    # before_turn excludes that turn and the later ones.
    second = await store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="Again?", client_message_id="m-2"
    )
    assert [
        t.turn_id for t in await store.transcript(conversation.id, before_turn=second.turn_id)
    ] == [turn.turn_id]

    # the conversation rolled the cost up
    done = await store.get_conversation(conversation.id, user_id=user_id)
    assert done is not None and done.total_cost_usd == pytest.approx(0.002)


async def test_finish_turn_applies_once(store_env: Any) -> None:
    store, user_id, _paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="Q", client_message_id="m-1"
    )
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(status=TurnStatus.COMPLETED, content_md="first", cost_usd=0.01),
    )
    # a second finish (a retry, or a racing owner) is ignored: no double cost, no overwrite
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(status=TurnStatus.FAILED, content_md="second", cost_usd=0.99),
    )
    done = await store.get_conversation(conversation.id, user_id=user_id)
    assert done is not None and done.total_cost_usd == pytest.approx(0.01)
    turns = await store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.COMPLETED and turns[0].assistant_content == "first"


async def test_finish_turn_rolls_the_cost_up_over_turns(store_env: Any) -> None:
    store, user_id, _paper_id, _pg = store_env
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    for index, cost in enumerate((0.01, 0.02)):
        turn = await store.begin_turn(
            conversation_id=conversation.id,
            user_id=user_id,
            content=f"Q{index}",
            client_message_id=f"m-{index}",
        )
        await store.finish_turn(
            turn_id=turn.turn_id,
            outcome=TurnOutcome(status=TurnStatus.COMPLETED, content_md="a", cost_usd=cost),
        )
    done = await store.get_conversation(conversation.id, user_id=user_id)
    assert done is not None and done.total_cost_usd == pytest.approx(0.03)


async def test_cancel_guards(store_env: Any) -> None:
    store, user_id, _paper_id, _pg = store_env
    other = uuid.uuid4()
    conversation = await store.create_conversation(
        user_id=user_id, scope=ChatScope.LIBRARY, paper_id=None
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user_id, content="hi", client_message_id="m-1"
    )
    assert await store.cancel_requested(turn.turn_id) is False
    assert await store.request_cancel(turn.turn_id, user_id=other) is False
    assert await store.request_cancel(turn.turn_id, user_id=user_id) is True
    assert await store.cancel_requested(turn.turn_id) is True
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(status=TurnStatus.COMPLETED, content_md="done", cost_usd=0.0),
    )
    assert await store.request_cancel(turn.turn_id, user_id=user_id) is False
    assert await store.cancel_requested(uuid.uuid4()) is False


# --- Postgres-only: rows, concurrency, snapshots, cascades -----------------------------------


async def test_begin_turn_of_another_users_conversation_fails(pg: Any) -> None:
    store = build_chat_store(pg)
    user, other = await _user(pg, USER_EMAIL), await _user(pg, OTHER_EMAIL)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.LIBRARY, paper_id=None
    )
    with pytest.raises(LookupError):
        await store.begin_turn(
            conversation_id=conversation.id,
            user_id=other,
            content="hi",
            client_message_id="client-x",
        )


async def test_concurrent_begin_turn_same_client_message_id(pg: Any, monkeypatch: Any) -> None:
    """Two processes resubmitting the same message run one turn: the barrier forces both past the
    lookup before either INSERTs, so the loser's INSERT hits the unique constraint and falls back to
    the lookup."""
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.LIBRARY, paper_id=None
    )
    entered = 0
    release = asyncio.Event()
    original_find_turn = PgChatStore._find_turn

    async def barrier_find_turn(
        self: Any, session: Any, conversation_id: Any, client_message_id: Any
    ) -> Any:
        nonlocal entered
        entered += 1
        if entered == 2:
            release.set()
        await release.wait()
        return await original_find_turn(self, session, conversation_id, client_message_id)

    monkeypatch.setattr(PgChatStore, "_find_turn", barrier_find_turn)
    results = await asyncio.gather(
        store.begin_turn(
            conversation_id=conversation.id,
            user_id=user,
            content="same message",
            client_message_id="race-1",
        ),
        store.begin_turn(
            conversation_id=conversation.id,
            user_id=user,
            content="same message",
            client_message_id="race-1",
        ),
    )
    assert {r.turn_id for r in results} == {results[0].turn_id}
    assert sum(1 for r in results if r.created) == 1
    async with pg() as session:
        count = (
            await session.execute(
                select(func.count()).where(
                    ChatMessage.conversation_id == conversation.id,
                    ChatMessage.client_message_id == "race-1",
                )
            )
        ).scalar_one()
    assert count == 1


async def test_concurrent_finish_turn_loses_no_cost(pg: Any, monkeypatch: Any) -> None:
    """Two turns of one conversation finishing together: the barrier forces both message
    UPDATEs to run before either roll-up, and the atomic ``total_cost_usd + :cost`` loses
    nothing."""
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.LIBRARY, paper_id=None
    )
    turns = [
        await store.begin_turn(
            conversation_id=conversation.id,
            user_id=user,
            content=f"Q{i}",
            client_message_id=f"m-{i}",
        )
        for i in range(2)
    ]
    # barrier on the conversation roll-up UPDATE: both turns finish their message first
    arrived = 0
    release = asyncio.Event()
    original_execute = AsyncSession.execute

    async def barrier_execute(self: Any, statement: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal arrived
        if isinstance(statement, Update) and statement.table is ChatConversation.__table__:
            arrived += 1
            if arrived == 2:
                release.set()
            await release.wait()
        return await original_execute(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "execute", barrier_execute)
    await asyncio.gather(
        *(
            store.finish_turn(
                turn_id=turn.turn_id,
                outcome=TurnOutcome(status=TurnStatus.COMPLETED, content_md="a", cost_usd=0.05),
            )
            for turn in turns
        )
    )
    done = await store.get_conversation(conversation.id, user_id=user)
    assert done is not None and done.total_cost_usd == pytest.approx(0.10)


async def test_record_step_stores_json_safe_arguments(pg: Any) -> None:
    """A UUID inside the tool content is serialized in JSON mode, not a flush error."""
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user, content="Q", client_message_id="m-1"
    )
    inner = uuid.uuid4()
    await store.record_step(
        turn_id=turn.turn_id,
        step=StepRecord(
            step=1,
            tool_calls=[
                ToolCallRecord(
                    call_id="c1",
                    tool_name="get_paper",
                    arguments={"paper": inner},
                    result={"id": inner},
                )
            ],
        ),
    )
    async with pg() as session:
        row = (await session.execute(select(ChatToolCall))).scalar_one()
    assert row.arguments == {"paper": str(inner)}
    assert row.result == {"id": str(inner)}
    assert row.ordinal == 0


async def test_tool_call_order_within_a_step_is_the_ordinal(pg: Any) -> None:
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user, content="Q", client_message_id="m-1"
    )
    await store.record_step(
        turn_id=turn.turn_id,
        step=StepRecord(
            step=1,
            tool_calls=[
                ToolCallRecord(call_id=f"call-{i}", tool_name="t", arguments={}, result={})
                for i in range(5)
            ],
        ),
    )
    async with pg() as session:
        rows = (
            await session.execute(
                select(ChatToolCall.call_id, ChatToolCall.ordinal)
                .where(ChatToolCall.step == 1)
                .order_by(ChatToolCall.step, ChatToolCall.ordinal, ChatToolCall.id)
            )
        ).all()
    assert [r[0] for r in rows] == [f"call-{i}" for i in range(5)]
    assert [r[1] for r in rows] == list(range(5))


async def test_finish_turn_persists_the_outcome_on_the_message(pg: Any) -> None:
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user, content="Q", client_message_id="m-1"
    )
    citations = {
        "@devlin2019bert, p. 4": CitationRecord(
            citation_key="devlin2019bert",
            paper_id=paper_id,
            page_from=4,
            page_to=4,
            status=CitationStatus.VERIFIED,
        )
    }
    await store.finish_turn(
        turn_id=turn.turn_id,
        outcome=TurnOutcome(
            status=TurnStatus.COMPLETED,
            content_md="Fifteen percent.",
            citations=citations,
            input_tokens=1200,
            output_tokens=80,
            cost_usd=0.002,
            model="mistral/mistral-large-4",
            prompt_version="chat-1",
            steps=2,
            tool_calls=3,
        ),
    )
    async with pg() as session:
        assistant = (
            await session.execute(
                select(ChatMessage).where(
                    ChatMessage.turn_id == turn.turn_id, ChatMessage.role == "assistant"
                )
            )
        ).scalar_one()
        row = await session.get(ChatConversation, conversation.id)
    assert assistant.status is TurnStatus.COMPLETED
    assert assistant.content_md == "Fifteen percent."
    assert assistant.input_tokens == 1200 and assistant.output_tokens == 80
    assert assistant.cost_usd == Decimal("0.002000")
    assert assistant.model == "mistral/mistral-large-4"
    assert assistant.prompt_version == "chat-1"
    assert assistant.step_count == 2 and assistant.tool_call_count == 3
    assert assistant.citations is not None
    stored = CitationRecord.model_validate(assistant.citations["@devlin2019bert, p. 4"])
    assert stored.status is CitationStatus.VERIFIED and stored.page_from == 4
    assert row is not None and row.total_cost_usd == Decimal("0.002000")


async def test_create_proposal_snapshots_the_note(pg: Any) -> None:
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user, content="note this", client_message_id="m-1"
    )

    # No note yet: the snapshot is NULL.
    proposal = await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=user,
        paper_id=paper_id,
        mode=ProposalMode.APPEND,
        text="Masking ratio: 15%.",
    )
    assert proposal.status is ProposalStatus.PENDING
    assert proposal.conversation_id == conversation.id
    assert proposal.turn_id == turn.turn_id
    async with pg() as session:
        row = await session.get(ChatProposal, proposal.id)
        assert row is not None and row.note_updated_at_snapshot is None
        assert row.message_id is not None and row.turn_id == turn.turn_id

    # With a note: the snapshot is the note's updated_at.
    async with pg.begin() as session:
        note = UserPaperState(user_id=user, paper_id=paper_id, note_md="existing")
        note.updated_at = datetime(2026, 1, 1, tzinfo=UTC)
        session.add(note)
    second = await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=user,
        paper_id=paper_id,
        mode=ProposalMode.REPLACE,
        text="Replace it.",
    )
    async with pg() as session:
        row = await session.get(ChatProposal, second.id)
    assert row is not None
    assert row.note_updated_at_snapshot == datetime(2026, 1, 1, tzinfo=UTC)


async def test_deleting_a_paper_keeps_its_conversations(pg: Any) -> None:
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    async with pg.begin() as session:
        paper = await session.get(Paper, paper_id)
        await session.delete(paper)
    kept = await store.get_conversation(conversation.id, user_id=user)
    assert kept is not None and kept.paper_id is None


async def test_deleting_a_user_cascades_their_chat(pg: Any) -> None:
    store = build_chat_store(pg)
    user = await _user(pg, USER_EMAIL)
    paper_id = await _paper(pg)
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.PAPER, paper_id=paper_id
    )
    turn = await store.begin_turn(
        conversation_id=conversation.id, user_id=user, content="Q", client_message_id="m-1"
    )
    await store.create_proposal(
        turn_id=turn.turn_id,
        user_id=user,
        paper_id=paper_id,
        mode=ProposalMode.APPEND,
        text="note",
    )
    async with pg.begin() as session:
        row = await session.get(User, user)
        await session.delete(row)
    async with pg() as session:
        counts = (
            await session.execute(
                text(
                    "SELECT (SELECT count(*) FROM chat_conversations), "
                    "(SELECT count(*) FROM chat_messages), (SELECT count(*) FROM chat_proposals)"
                )
            )
        ).one()
    assert counts == (0, 0, 0)
