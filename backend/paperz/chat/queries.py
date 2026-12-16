"""API-side read queries over the chat tables (sprint 7, lane C3).

The write side and the turn lifecycle go through the frozen
:class:`~paperz.contracts.chat.ChatStore` (:mod:`paperz.chat.store`); this module holds the reads
the chat routes serve — the conversation list with its keyset cursor, the detail (messages with
their tool activity and citations, pending proposals, the running turn), the steps of one message
and the proposal lookups with ownership. Every function takes the request's session and only
ever touches the caller's rows: a conversation, message or proposal of another user is not found
(404 in the route).

The list cursor is ``base64url(JSON {"k": [<updated_at ISO>, <id>]})``: the keyset on
``(updated_at DESC, id DESC)``, so a page boundary inside equal timestamps never repeats or skips
a row. A cursor that is not a pair of a timezone-aware ISO timestamp and a UUID decodes to
:class:`InvalidCursor` (a 422 in the route).
"""

import base64
import binascii
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.chat import (
    ChatScope,
    CitationRecord,
    ProposalStatus,
    TurnStatus,
)
from paperz.models.chat import ChatConversation, ChatMessage, ChatProposal, ChatToolCall
from paperz.models.papers import Paper
from paperz.models.users import UserPaperState
from paperz.queue.service import authors_by_paper, list_item
from paperz.schemas.chat import (
    ChatCitationOut,
    ChatConversationDetail,
    ChatConversationOut,
    ChatMessageOut,
    ChatProposalOut,
    ToolActivityOut,
)
from paperz.schemas.papers import PaperListItem

__all__ = [
    "InvalidCursor",
    "conversation_detail",
    "conversation_list_items",
    "decode_conversation_cursor",
    "delete_conversation",
    "encode_conversation_cursor",
    "finalize_turn_failed",
    "get_owned_conversation",
    "get_owned_message",
    "get_owned_proposal",
    "get_owned_proposal_for_update",
    "get_owned_turn",
    "get_turn_assistant_message",
    "list_conversations",
    "note_updated_at",
    "proposal_out",
    "running_turn_id",
    "set_proposal_decided",
    "tool_calls_for_message",
    "update_conversation_title",
]

LAST_MESSAGE_PREVIEW_CHARS = 200


class InvalidCursor(ValueError):
    """The cursor is not a valid conversation-list cursor."""


def encode_conversation_cursor(updated_at: datetime, conversation_id: UUID) -> str:
    """The cursor after the row ``(updated_at, conversation_id)``."""
    payload = json.dumps({"k": [updated_at.isoformat(), str(conversation_id)]}).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def decode_conversation_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Decode a cursor back to its ``(updated_at, conversation_id)`` keyset (UTC)."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded))
        key = payload["k"]
        updated_at = datetime.fromisoformat(key[0])
        if updated_at.tzinfo is None:
            raise InvalidCursor("cursor timestamp has no timezone")
        return updated_at.astimezone(UTC), UUID(key[1])
    except (binascii.Error, ValueError, OverflowError, KeyError, TypeError, IndexError) as exc:
        raise InvalidCursor(f"invalid cursor: {exc}") from exc


# --- conversations -----------------------------------------------------------------


async def get_owned_conversation(
    session: AsyncSession, conversation_id: UUID, user_id: UUID
) -> ChatConversation | None:
    """The conversation when it exists and belongs to the caller, else ``None``."""
    return (
        await session.execute(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id, ChatConversation.user_id == user_id
            )
        )
    ).scalar_one_or_none()


async def list_conversations(
    session: AsyncSession,
    *,
    user_id: UUID,
    scope: ChatScope | None,
    paper_id: UUID | None,
    after: tuple[datetime, UUID] | None,
    limit: int,
) -> tuple[list[ChatConversation], str | None]:
    """The caller's conversations, most recently updated first (optionally by scope or paper),
    with the keyset cursor of the page."""
    stmt = select(ChatConversation).where(ChatConversation.user_id == user_id)
    if scope is not None:
        stmt = stmt.where(ChatConversation.scope == scope)
    if paper_id is not None:
        stmt = stmt.where(ChatConversation.paper_id == paper_id)
    if after is not None:
        updated_at, conversation_id = after
        stmt = stmt.where(
            or_(
                ChatConversation.updated_at < updated_at,
                and_(
                    ChatConversation.updated_at == updated_at,
                    ChatConversation.id < conversation_id,
                ),
            )
        )
    stmt = stmt.order_by(ChatConversation.updated_at.desc(), ChatConversation.id.desc()).limit(
        limit + 1
    )
    rows = list((await session.execute(stmt)).scalars().all())
    next_cursor: str | None = None
    if len(rows) > limit:
        rows = rows[:limit]
        last = rows[-1]
        next_cursor = encode_conversation_cursor(last.updated_at, last.id)
    return rows, next_cursor


async def _paper_list_items(
    session: AsyncSession, paper_ids: Sequence[UUID]
) -> dict[UUID, PaperListItem]:
    """The ``PaperListItem`` of each given paper that still exists (a deleted paper is missing)."""
    if not paper_ids:
        return {}
    papers = list(
        (await session.execute(select(Paper).where(Paper.id.in_(paper_ids)))).scalars().all()
    )
    authors = await authors_by_paper(session, [p.id for p in papers])
    return {p.id: list_item(p, authors.get(p.id, [])) for p in papers}


def _preview(content_md: str) -> str:
    line = " ".join(content_md.split())
    if len(line) <= LAST_MESSAGE_PREVIEW_CHARS:
        return line
    return line[: LAST_MESSAGE_PREVIEW_CHARS - 1].rstrip() + "…"


async def conversation_list_items(
    session: AsyncSession, rows: Sequence[ChatConversation]
) -> list[ChatConversationOut]:
    """The list view of the given conversations: paper list item, last-message preview, message
    count (batched: one query per aggregate, no N+1). The preview is the newest message with
    content — the user message while a turn is still running (the assistant row is empty)."""
    if not rows:
        return []
    ids = [row.id for row in rows]
    papers = await _paper_list_items(session, [row.paper_id for row in rows if row.paper_id])
    counts = dict(
        (
            await session.execute(
                select(ChatMessage.conversation_id, func.count())
                .where(ChatMessage.conversation_id.in_(ids))
                .group_by(ChatMessage.conversation_id)
            )
        ).all()
    )
    # DISTINCT ON (conversation_id) picks one row per conversation, newest first — and only the
    # preview-length slice of its content is read, not every message's full text.
    previews_stmt = (
        select(
            ChatMessage.conversation_id,
            func.left(ChatMessage.content_md, LAST_MESSAGE_PREVIEW_CHARS + 1),
        )
        .where(ChatMessage.conversation_id.in_(ids))
        .ext(distinct_on(ChatMessage.conversation_id))
        .order_by(
            ChatMessage.conversation_id,
            ChatMessage.created_at.desc(),
            (ChatMessage.content_md == "").asc(),  # non-empty wins the timestamp tie
            (ChatMessage.role == "user").asc(),  # the assistant row wins it too
            ChatMessage.id.desc(),
        )
    )
    previews: dict[UUID, str] = dict((await session.execute(previews_stmt)).all())
    return [
        ChatConversationOut(
            id=row.id,
            scope=ChatScope(row.scope),
            paper=papers.get(row.paper_id) if row.paper_id else None,
            title=row.title,
            created_at=row.created_at,
            updated_at=row.updated_at,
            last_message_preview=(_preview(previews[row.id]) if row.id in previews else None),
            total_cost_usd=float(row.total_cost_usd or 0),
            message_count=counts.get(row.id, 0),
        )
        for row in rows
    ]


async def update_conversation_title(
    session: AsyncSession, row: ChatConversation, title: str
) -> None:
    row.title = title
    # Set explicitly: the column's ORM ``onupdate`` would leave it expired after the flush.
    row.updated_at = datetime.now(UTC)
    await session.flush()


async def delete_conversation(session: AsyncSession, conversation_id: UUID) -> None:
    """Delete the conversation (messages, tool calls and proposals cascade)."""
    await session.execute(delete(ChatConversation).where(ChatConversation.id == conversation_id))
    await session.flush()


async def running_turn_id(session: AsyncSession, conversation_id: UUID) -> UUID | None:
    """The id of the conversation's turn still running, if any."""
    return (
        await session.execute(
            select(ChatMessage.turn_id)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.role == "assistant",
                ChatMessage.status == TurnStatus.RUNNING,
            )
            .limit(1)
        )
    ).scalar_one_or_none()


# --- the detail view -------------------------------------------------------------------


_MESSAGE_ORDER = (
    ChatMessage.created_at,
    (ChatMessage.role == "user").desc(),  # the user message first on equal timestamps
    ChatMessage.id,
)
"""The transcript order of a conversation's messages (deterministic on equal timestamps)."""


def _citation_out(record: CitationRecord) -> ChatCitationOut:
    return ChatCitationOut(
        citation_key=record.citation_key,
        paper_id=record.paper_id,
        page_from=record.page_from,
        page_to=record.page_to,
        status=record.status,
    )


async def tool_calls_for_message(session: AsyncSession, message_id: UUID) -> list[ChatToolCall]:
    """The tool calls of one assistant message with their full arguments/results (the /steps
    view), by step then call order."""
    return list(
        (
            await session.execute(
                select(ChatToolCall)
                .where(ChatToolCall.message_id == message_id)
                .order_by(ChatToolCall.step, ChatToolCall.ordinal, ChatToolCall.id)
            )
        )
        .scalars()
        .all()
    )


async def conversation_detail(
    session: AsyncSession, row: ChatConversation
) -> ChatConversationDetail:
    """The detail view: the conversation, its messages with tool activity and citations, the
    pending proposals and the running turn id."""
    messages = list(
        (
            await session.execute(
                select(ChatMessage)
                .where(ChatMessage.conversation_id == row.id)
                .order_by(*_MESSAGE_ORDER)
            )
        )
        .scalars()
        .all()
    )
    # Only the columns the activity lines need — not each call's full arguments/result.
    activity_rows = (
        (
            await session.execute(
                select(
                    ChatToolCall.message_id,
                    ChatToolCall.step,
                    ChatToolCall.ordinal,
                    ChatToolCall.call_id,
                    ChatToolCall.tool_name,
                    ChatToolCall.label,
                    ChatToolCall.summary,
                    ChatToolCall.is_error,
                    ChatToolCall.duration_ms,
                )
                .where(ChatToolCall.message_id.in_([m.id for m in messages]))
                .order_by(
                    ChatToolCall.message_id,
                    ChatToolCall.step,
                    ChatToolCall.ordinal,
                    ChatToolCall.id,
                )
            )
        ).all()
        if messages
        else []
    )
    by_message: dict[UUID, list[ToolActivityOut]] = {}
    for call in activity_rows:
        by_message.setdefault(call.message_id, []).append(
            ToolActivityOut(
                call_id=call.call_id,
                name=call.tool_name,
                label=call.label,
                summary=call.summary,
                is_error=call.is_error,
                duration_ms=call.duration_ms,
            )
        )

    message_outs: list[ChatMessageOut] = []
    for message in messages:
        citations = {
            key: _citation_out(CitationRecord.model_validate(value))
            for key, value in (message.citations or {}).items()
        }
        message_outs.append(
            ChatMessageOut(
                id=message.id,
                turn_id=message.turn_id,
                role=message.role,
                content_md=message.content_md,
                status=TurnStatus(message.status) if message.status else None,
                citations=citations,
                tool_activity=by_message.get(message.id, []),
                cost_usd=float(message.cost_usd) if message.cost_usd is not None else None,
                input_tokens=message.input_tokens,
                output_tokens=message.output_tokens,
                created_at=message.created_at,
            )
        )

    proposals = list(
        (
            await session.execute(
                select(ChatProposal)
                .where(
                    ChatProposal.conversation_id == row.id,
                    ChatProposal.status == ProposalStatus.PENDING,
                )
                .order_by(ChatProposal.created_at)
            )
        )
        .scalars()
        .all()
    )
    proposal_outs = await _proposal_outs(session, proposals)
    items = await conversation_list_items(session, [row])
    return ChatConversationDetail(
        conversation=items[0],
        messages=message_outs,
        pending_proposals=proposal_outs,
        running_turn_id=await running_turn_id(session, row.id),
    )


# --- messages, turns -----------------------------------------------------------------


async def get_owned_message(
    session: AsyncSession, message_id: UUID, user_id: UUID
) -> ChatMessage | None:
    """The message when it exists and its conversation belongs to the caller, else ``None``."""
    return (
        await session.execute(
            select(ChatMessage)
            .join(ChatConversation, ChatMessage.conversation_id == ChatConversation.id)
            .where(ChatMessage.id == message_id, ChatConversation.user_id == user_id)
        )
    ).scalar_one_or_none()


async def get_owned_turn(
    session: AsyncSession, turn_id: UUID, user_id: UUID
) -> tuple[ChatMessage, ChatConversation] | None:
    """The assistant message of the turn and its conversation, when the conversation belongs to
    the caller; else ``None`` (another user's turn: 404 in the route)."""
    return (
        await session.execute(
            select(ChatMessage, ChatConversation)
            .join(ChatConversation, ChatMessage.conversation_id == ChatConversation.id)
            .where(
                ChatMessage.turn_id == turn_id,
                ChatMessage.role == "assistant",
                ChatConversation.user_id == user_id,
            )
        )
    ).first()


async def get_turn_assistant_message(
    session: AsyncSession, turn_id: UUID, user_id: UUID
) -> ChatMessage | None:
    """The assistant message of the turn when its conversation belongs to the caller, else
    ``None``."""
    turn = await get_owned_turn(session, turn_id, user_id)
    return turn[0] if turn is not None else None


async def finalize_turn_failed(session: AsyncSession, turn_id: UUID) -> bool:
    """Finalize a ``running`` turn as ``failed`` (its partial text is kept) through a conditional
    UPDATE — ``True`` when a row was finalized. The guard ``status = 'running'`` makes it
    once-only and safe against races with a finishing owner."""
    result = await session.execute(
        update(ChatMessage)
        .where(
            ChatMessage.turn_id == turn_id,
            ChatMessage.role == "assistant",
            ChatMessage.status == TurnStatus.RUNNING,
        )
        .values(status=TurnStatus.FAILED)
        .returning(ChatMessage.id)
    )
    if result.first() is None:
        return False
    await session.execute(
        update(ChatConversation)
        .where(
            ChatConversation.id.in_(
                select(ChatMessage.conversation_id).where(ChatMessage.turn_id == turn_id)
            )
        )
        .values(updated_at=datetime.now(UTC))
    )
    await session.flush()
    return True


# --- proposals -------------------------------------------------------------------------


async def get_owned_proposal(
    session: AsyncSession, proposal_id: UUID, user_id: UUID
) -> ChatProposal | None:
    """The proposal when it exists and belongs to the caller (its conversation and its user),
    else ``None``."""
    return (
        await session.execute(
            select(ChatProposal)
            .join(ChatConversation, ChatProposal.conversation_id == ChatConversation.id)
            .where(
                ChatProposal.id == proposal_id,
                ChatProposal.user_id == user_id,
                ChatConversation.user_id == user_id,
            )
        )
    ).scalar_one_or_none()


async def get_owned_proposal_for_update(
    session: AsyncSession, proposal_id: UUID, user_id: UUID
) -> ChatProposal | None:
    """Like :func:`get_owned_proposal`, but with ``SELECT ... FOR UPDATE`` on the proposal row
    (re-read with ``populate_existing``), so a double-click confirm/reject serializes on it and
    re-checks the status instead of racing."""
    return (
        await session.execute(
            select(ChatProposal)
            .join(ChatConversation, ChatProposal.conversation_id == ChatConversation.id)
            .where(
                ChatProposal.id == proposal_id,
                ChatProposal.user_id == user_id,
                ChatConversation.user_id == user_id,
            )
            .with_for_update(of=ChatProposal)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def lock_note_row(
    session: AsyncSession, user_id: UUID, paper_id: UUID
) -> UserPaperState | None:
    """Lock the caller's ``user_paper_state`` row for the note write (``FOR UPDATE``,
    ``populate_existing`` so the read sees the latest committed values after the lock), so a note
    edited during a confirm is seen before the snapshot comparison."""
    return (
        await session.execute(
            select(UserPaperState)
            .where(UserPaperState.user_id == user_id, UserPaperState.paper_id == paper_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def lock_note_pair(session: AsyncSession, user_id: UUID, paper_id: UUID) -> None:
    """A transaction-scoped advisory lock on the (user, paper) note pair, serializing the note
    upsert when the caller has no ``user_paper_state`` row yet (the insert path, where a row lock
    cannot be taken)."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"note:{user_id}:{paper_id}"},
    )


async def note_updated_at(session: AsyncSession, user_id: UUID, paper_id: UUID) -> datetime | None:
    """The caller's note ``updated_at`` on the paper (``None`` when they have no row)."""
    return await session.scalar(
        select(UserPaperState.updated_at).where(
            UserPaperState.user_id == user_id,
            UserPaperState.paper_id == paper_id,
        )
    )


async def _proposal_outs(
    session: AsyncSession, rows: Sequence[ChatProposal]
) -> list[ChatProposalOut]:
    papers = await _paper_list_items(session, [row.paper_id for row in rows])
    return [
        ChatProposalOut(
            id=row.id,
            paper=papers[row.paper_id],
            mode=row.mode,
            text=row.text,
            status=row.status,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def proposal_out(session: AsyncSession, row: ChatProposal) -> ChatProposalOut:
    return (await _proposal_outs(session, [row]))[0]


async def set_proposal_decided(
    session: AsyncSession, row: ChatProposal, status: ProposalStatus
) -> None:
    row.status = status
    row.decided_at = datetime.now(UTC)
    await session.flush()
