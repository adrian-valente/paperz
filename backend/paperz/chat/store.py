"""Chat persistence over Postgres (sprint 7, lane C3): conversations, messages, tool calls,
note proposals. Implements the frozen :class:`~paperz.contracts.chat.ChatStore`.

**Rule 6 of the harness rules**: no database session is held while the model streams — every
method here opens and closes its own short session from the sessionmaker (``begin()`` for
writes, a plain session for reads), exactly like :class:`paperz.llm.pg_repos.PgPromptRepo`.

Idempotency and ownership follow the fake (:class:`paperz.contracts.fakes.InMemoryChatStore`):
``begin_turn`` is idempotent on ``(conversation_id, client_message_id)`` — the unique constraint
plus a lookup, safe under a race (an ``IntegrityError`` on the insert falls back to the lookup);
``get_conversation`` and ``request_cancel`` only ever see the caller's rows. The conversation
title comes from the first user message (:func:`paperz.contracts.fakes.conversation_title`), and
``finish_turn`` rolls the turn's cost up to the conversation.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.chat import (
    ChatScope,
    ChatStore,
    ConversationRecord,
    Evidence,
    ProposalMode,
    ProposalRecord,
    ProposalStatus,
    StepRecord,
    ToolCallRecord,
    TranscriptTurn,
    TurnOutcome,
    TurnStart,
    TurnStatus,
)
from paperz.contracts.fakes import conversation_title
from paperz.models.chat import ChatConversation, ChatMessage, ChatProposal, ChatToolCall
from paperz.models.users import UserPaperState

__all__ = ["PgChatStore", "build_chat_store"]

_ANY_DICT = TypeAdapter(dict[str, Any])
"""JSON-safe serialization of a tool call's arguments/result (a UUID inside the content must not
fail the flush: dumped in ``mode="json"``)."""


def _cost(value: float) -> Decimal:
    """A cost as a ``Numeric`` column value (asyncpg wants ``Decimal``, not ``float``)."""
    return Decimal(str(value))


def _conversation_record(row: ChatConversation) -> ConversationRecord:
    return ConversationRecord(
        id=row.id,
        user_id=row.user_id,
        scope=ChatScope(row.scope),
        paper_id=row.paper_id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
        total_cost_usd=float(row.total_cost_usd or 0),
    )


class PgChatStore:
    """``ChatStore`` on the tables of :mod:`paperz.models.chat`; short sessions only."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    # -- conversations ---------------------------------------------------------------

    async def create_conversation(
        self, *, user_id: UUID, scope: ChatScope, paper_id: UUID | None
    ) -> ConversationRecord:
        async with self._sessionmaker.begin() as session:
            row = ChatConversation(user_id=user_id, scope=scope, paper_id=paper_id, title="")
            session.add(row)
            await session.flush()
            return _conversation_record(row)

    async def get_conversation(
        self, conversation_id: UUID, *, user_id: UUID
    ) -> ConversationRecord | None:
        async with self._sessionmaker() as session:
            row = await session.get(ChatConversation, conversation_id)
            if row is None or row.user_id != user_id:
                return None
            return _conversation_record(row)

    # -- turns -----------------------------------------------------------------------

    async def _find_turn(
        self, session: AsyncSession, conversation_id: UUID, client_message_id: str
    ) -> TurnStart | None:
        user_message = (
            await session.execute(
                select(ChatMessage).where(
                    ChatMessage.conversation_id == conversation_id,
                    ChatMessage.client_message_id == client_message_id,
                )
            )
        ).scalar_one_or_none()
        if user_message is None:
            return None
        assistant = await self._assistant_message(session, user_message.turn_id)
        status = assistant.status if assistant.status is not None else TurnStatus.RUNNING
        return TurnStart(
            turn_id=user_message.turn_id,
            user_message_id=user_message.id,
            assistant_message_id=assistant.id,
            created=False,
            status=status,
        )

    async def _assistant_message(self, session: AsyncSession, turn_id: UUID) -> ChatMessage:
        row = (
            await session.execute(
                select(ChatMessage).where(
                    ChatMessage.turn_id == turn_id, ChatMessage.role == "assistant"
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise LookupError(f"no assistant message for turn {turn_id}")
        return row

    async def begin_turn(
        self, *, conversation_id: UUID, user_id: UUID, content: str, client_message_id: str
    ) -> TurnStart:
        try:
            async with self._sessionmaker.begin() as session:
                conversation = await session.get(ChatConversation, conversation_id)
                if conversation is None or conversation.user_id != user_id:
                    raise LookupError(f"no conversation {conversation_id} for user {user_id}")
                existing = await self._find_turn(session, conversation_id, client_message_id)
                if existing is not None:
                    return existing
                turn_id = uuid.uuid4()
                user_message = ChatMessage(
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    role="user",
                    content_md=content,
                    client_message_id=client_message_id,
                )
                assistant_message = ChatMessage(
                    conversation_id=conversation_id,
                    turn_id=turn_id,
                    role="assistant",
                    content_md="",
                    status=TurnStatus.RUNNING,
                )
                session.add_all([user_message, assistant_message])
                # Title from the first user message, only while the conversation is still untitled
                # (a conditional UPDATE: two concurrent first messages cannot both win); always
                # bump updated_at.
                await session.execute(
                    update(ChatConversation)
                    .where(ChatConversation.id == conversation_id)
                    .values(
                        # only the first user message titles the conversation
                        title=case(
                            (ChatConversation.title == "", conversation_title(content)),
                            else_=ChatConversation.title,
                        ),
                        updated_at=datetime.now(UTC),
                    )
                )
                await session.flush()
                return TurnStart(
                    turn_id=turn_id,
                    user_message_id=user_message.id,
                    assistant_message_id=assistant_message.id,
                    created=True,
                    status=TurnStatus.RUNNING,
                )
        except IntegrityError:
            # Lost the race on the unique (conversation_id, client_message_id): another
            # request stored the turn first — return it instead of running a second one.
            async with self._sessionmaker.begin() as session:
                existing = await self._find_turn(session, conversation_id, client_message_id)
            if existing is None:
                raise
            return existing

    async def transcript(
        self, conversation_id: UUID, *, before_turn: UUID | None = None
    ) -> list[TranscriptTurn]:
        async with self._sessionmaker() as session:
            # Two queries for the whole conversation: all its messages, then all their tool
            # calls (no per-turn queries).
            messages = list(
                (
                    await session.execute(
                        select(ChatMessage)
                        .where(ChatMessage.conversation_id == conversation_id)
                        .order_by(ChatMessage.created_at, ChatMessage.id)
                    )
                )
                .scalars()
                .all()
            )
            calls = (
                list(
                    (
                        await session.execute(
                            select(ChatToolCall)
                            .where(
                                ChatToolCall.message_id.in_(
                                    [m.id for m in messages if m.role == "assistant"]
                                )
                            )
                            .order_by(ChatToolCall.step, ChatToolCall.ordinal, ChatToolCall.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                if any(m.role == "assistant" for m in messages)
                else []
            )
            by_message: dict[UUID, list[ChatToolCall]] = {}
            for call in calls:
                by_message.setdefault(call.message_id, []).append(call)

            turns: list[TranscriptTurn] = []
            for user_message in (m for m in messages if m.role == "user"):
                if before_turn is not None and user_message.turn_id == before_turn:
                    break
                assistant = next(
                    (
                        m
                        for m in messages
                        if m.turn_id == user_message.turn_id and m.role == "assistant"
                    ),
                    None,
                )
                if assistant is None or assistant.status is None:
                    continue
                status = assistant.status
                if status is TurnStatus.RUNNING:
                    continue  # a running turn is not in the transcript yet
                by_step: dict[int, list[ToolCallRecord]] = {}
                for call in by_message.get(assistant.id, []):
                    by_step.setdefault(call.step, []).append(
                        ToolCallRecord(
                            call_id=call.call_id,
                            tool_name=call.tool_name,
                            arguments=call.arguments,
                            result=call.result,
                            evidence=[Evidence.model_validate(e) for e in call.evidence],
                            is_error=call.is_error,
                            label=call.label,
                            summary=call.summary,
                            duration_ms=call.duration_ms,
                        )
                    )
                # The step text/usage come from the message's ``steps`` jsonb, the tool calls from
                # ``chat_tool_calls``; a step with only text (no calls) is stored too.
                stored_steps = {int(entry["step"]): entry for entry in (assistant.steps or [])}
                step_numbers = sorted(set(stored_steps) | set(by_step))
                turns.append(
                    TranscriptTurn(
                        turn_id=user_message.turn_id,
                        user_content=user_message.content_md,
                        assistant_content=assistant.content_md,
                        status=status,
                        steps=[
                            StepRecord(
                                step=number,
                                text=str(stored_steps.get(number, {}).get("text", "")),
                                input_tokens=int(
                                    stored_steps.get(number, {}).get("input_tokens", 0)
                                ),
                                output_tokens=int(
                                    stored_steps.get(number, {}).get("output_tokens", 0)
                                ),
                                cost_usd=float(stored_steps.get(number, {}).get("cost_usd", 0.0)),
                                tool_calls=by_step.get(number, []),
                            )
                            for number in step_numbers
                        ],
                    )
                )
            return turns

    async def record_step(self, *, turn_id: UUID, step: StepRecord) -> None:
        async with self._sessionmaker.begin() as session:
            message = await self._assistant_message(session, turn_id)
            if message.status is not TurnStatus.RUNNING:
                return  # the turn already finished: a late step is a no-op
            # The step itself (text and usage) is appended to the message's ``steps`` jsonb, so a
            # text-only step is stored too; the tool calls go to ``chat_tool_calls`` with their
            # ordinal (the call order within the step).
            steps = list(message.steps or [])
            steps.append(
                {
                    "step": step.step,
                    "text": step.text,
                    "input_tokens": step.input_tokens,
                    "output_tokens": step.output_tokens,
                    "cost_usd": step.cost_usd,
                }
            )
            message.steps = steps
            for ordinal, call in enumerate(step.tool_calls):
                session.add(
                    ChatToolCall(
                        message_id=message.id,
                        step=step.step,
                        ordinal=ordinal,
                        call_id=call.call_id,
                        tool_name=call.tool_name,
                        arguments=_ANY_DICT.dump_python(call.arguments, mode="json"),
                        result=_ANY_DICT.dump_python(call.result, mode="json"),
                        evidence=[e.model_dump(mode="json") for e in call.evidence],
                        is_error=call.is_error,
                        label=call.label,
                        summary=call.summary,
                        duration_ms=call.duration_ms,
                    )
                )

    async def save_partial(self, *, turn_id: UUID, content_md: str) -> None:
        async with self._sessionmaker.begin() as session:
            # Conditional UPDATE: a late partial after the turn finished is a no-op.
            await session.execute(
                update(ChatMessage)
                .where(
                    ChatMessage.turn_id == turn_id,
                    ChatMessage.role == "assistant",
                    ChatMessage.status == TurnStatus.RUNNING,
                )
                .values(content_md=content_md)
            )

    async def finish_turn(self, *, turn_id: UUID, outcome: TurnOutcome) -> None:
        """Finalize the turn. **Applies once**: the conditional UPDATE only matches a ``running``
        assistant row, so a later call (or a call for a turn whose conversation was deleted in the
        meantime) is a no-op instead of adding the cost twice or overwriting a final status. The
        cost roll-up is one atomic ``total_cost_usd = total_cost_usd + :cost`` on the
        conversation, so two turns of one conversation finishing together cannot lose an update.
        """
        async with self._sessionmaker.begin() as session:
            result = await session.execute(
                update(ChatMessage)
                .where(
                    ChatMessage.turn_id == turn_id,
                    ChatMessage.role == "assistant",
                    ChatMessage.status == TurnStatus.RUNNING,
                )
                .values(
                    status=outcome.status,
                    content_md=outcome.content_md,
                    citations={
                        key: citation.model_dump(mode="json")
                        for key, citation in outcome.citations.items()
                    },
                    model=outcome.model,
                    prompt_version=outcome.prompt_version,
                    input_tokens=outcome.input_tokens,
                    output_tokens=outcome.output_tokens,
                    cost_usd=_cost(outcome.cost_usd),
                    step_count=outcome.steps,
                    tool_call_count=outcome.tool_calls,
                )
                .returning(ChatMessage.conversation_id)
            )
            row = result.first()
            if row is None:
                return  # already finished (or the conversation is gone): applies once
            await session.execute(
                update(ChatConversation)
                .where(ChatConversation.id == row[0])
                .values(
                    total_cost_usd=ChatConversation.total_cost_usd + _cost(outcome.cost_usd),
                    updated_at=datetime.now(UTC),
                )
            )

    async def request_cancel(self, turn_id: UUID, *, user_id: UUID) -> bool:
        async with self._sessionmaker.begin() as session:
            row = (
                await session.execute(
                    select(ChatMessage, ChatConversation.user_id)
                    .join(ChatConversation, ChatMessage.conversation_id == ChatConversation.id)
                    .where(ChatMessage.turn_id == turn_id, ChatMessage.role == "assistant")
                )
            ).first()
            if row is None:
                return False
            message, owner_id = row
            if owner_id != user_id or message.status != TurnStatus.RUNNING:
                return False
            message.cancel_requested_at = datetime.now(UTC)
            return True

    async def cancel_requested(self, turn_id: UUID) -> bool:
        async with self._sessionmaker() as session:
            value = (
                await session.execute(
                    select(ChatMessage.cancel_requested_at).where(
                        ChatMessage.turn_id == turn_id, ChatMessage.role == "assistant"
                    )
                )
            ).scalar_one_or_none()
            return value is not None

    # -- proposals -------------------------------------------------------------------

    async def create_proposal(
        self, *, turn_id: UUID, user_id: UUID, paper_id: UUID, mode: ProposalMode, text: str
    ) -> ProposalRecord:
        async with self._sessionmaker.begin() as session:
            message = await self._assistant_message(session, turn_id)
            snapshot = (
                await session.execute(
                    select(UserPaperState.updated_at).where(
                        UserPaperState.user_id == user_id, UserPaperState.paper_id == paper_id
                    )
                )
            ).scalar_one_or_none()
            row = ChatProposal(
                conversation_id=message.conversation_id,
                message_id=message.id,
                turn_id=turn_id,
                user_id=user_id,
                paper_id=paper_id,
                mode=mode,
                text=text,
                note_updated_at_snapshot=snapshot,
            )
            session.add(row)
            await session.flush()
            return ProposalRecord(
                id=row.id,
                conversation_id=row.conversation_id,
                turn_id=row.turn_id,
                user_id=row.user_id,
                paper_id=row.paper_id,
                mode=ProposalMode(row.mode),
                text=row.text,
                status=ProposalStatus(row.status),
                created_at=row.created_at,
            )


def build_chat_store(sessionmaker: async_sessionmaker[AsyncSession]) -> ChatStore:
    """The Postgres chat store."""
    return PgChatStore(sessionmaker)
