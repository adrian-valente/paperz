"""Chat tables (sprint 7, migration 0026): conversations, messages, tool calls, note proposals.

The chat is an agent harness whose only access to the library is the tool registry
(:mod:`paperz.chat`); this module only defines the persistence. The interfaces are the frozen
:mod:`paperz.contracts.chat` (``ChatStore``, ``ChatHarness``); the Postgres implementation is
:mod:`paperz.chat.store`, the API reads them through :mod:`paperz.chat.queries`.

- ``chat_conversations``: one row per conversation of a user, scoped to one paper
  (``scope = 'paper'``, ``paper_id``) or to the whole library (``scope = 'library'``). Deleting the
  paper sets ``paper_id`` to NULL (``SET NULL``): the conversation survives, with the paper gone.
  ``title`` comes from the first user message (no model call); ``total_cost_usd`` is the roll-up of
  the finished turns' costs.
- ``chat_messages``: one ``user`` row and one ``assistant`` row per turn (they share ``turn_id``).
  ``client_message_id`` (unique per conversation) makes a resent message idempotent. The assistant
  row carries the turn's ``status`` (NULL on user rows), the final ``content_md``, the checked
  ``citations`` map, the model/prompt version and the usage; ``cancel_requested_at`` marks a running
  turn for cancellation (several API processes may run one turn's owner).
- ``chat_messages.steps`` (jsonb, assistant rows) holds one ``{step, text, input_tokens,
  output_tokens, cost_usd}`` entry per model step, so a text-only step is stored too;
  ``step_count`` / ``tool_call_count`` keep the finished turn's counters.
- ``chat_tool_calls``: one row per tool call of a step of an assistant message, with the arguments
  and the bounded result **as the model saw them**, the evidence and the timing; ``ordinal`` is
  the call's index within its step.
- ``chat_proposals``: a note proposal of a turn (``propose_note``); it becomes ``confirmed`` /
  ``rejected`` only through the API. ``note_updated_at_snapshot`` is the caller's note
  ``updated_at`` when the proposal was made: a confirm that finds a different value answers 409
  and never overwrites the note.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from paperz.contracts.chat import ChatScope, ProposalMode, ProposalStatus, TurnStatus
from paperz.models import Base
from paperz.models.enums import (
    chat_proposal_mode,
    chat_proposal_status,
    chat_scope,
    chat_turn_status,
)


class ChatConversation(Base):
    """``chat_conversations``: one conversation of one user, about one paper or the library."""

    __tablename__ = "chat_conversations"
    __table_args__ = (
        # The conversation list: the caller's conversations, most recently updated first.
        Index("ix_chat_conversations_user_id_updated_at", "user_id", "updated_at"),
        # The paper's conversations (the paper page lists them); NULL after the paper is deleted.
        Index("ix_chat_conversations_paper_id", "paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    scope: Mapped[ChatScope] = mapped_column(chat_scope)
    paper_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    title: Mapped[str] = mapped_column(Text, server_default="")
    total_cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ChatMessage(Base):
    """``chat_messages``: one ``user`` and one ``assistant`` row per turn (they share ``turn_id``).

    ``client_message_id`` is set on the user row only and unique per conversation, so resubmitting
    the same message never runs two turns. The assistant row carries the turn's status, the answer
    text (also updated between steps, so a crash keeps the partial answer), the citation map and
    the usage; ``cancel_requested_at`` marks a running turn for cancellation.
    """

    __tablename__ = "chat_messages"
    __table_args__ = (
        # The transcript: a conversation's messages, oldest first.
        Index("ix_chat_messages_conversation_id_created_at", "conversation_id", "created_at"),
        # One turn per (conversation, client message): the resend idempotency.
        Index(
            "uq_chat_messages_conversation_id_client_message_id",
            "conversation_id",
            "client_message_id",
            unique=True,
        ),
        # The turn's rows (finish/cancel/partial updates look them up by turn id).
        Index("ix_chat_messages_turn_id", "turn_id"),
        # The stale-turn sweep scans the running turns only.
        Index(
            "ix_chat_messages_running_created_at",
            "created_at",
            postgresql_where=text("status = 'running'::chat_turn_status"),
        ),
        CheckConstraint("role IN ('user', 'assistant')", name="role_user_or_assistant"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    role: Mapped[str] = mapped_column(Text)
    content_md: Mapped[str] = mapped_column(Text)
    status: Mapped[TurnStatus | None] = mapped_column(chat_turn_status)
    citations: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Per-step {step, text, input_tokens, output_tokens, cost_usd} of the answer (rule 9: every step
    # is stored; the tool calls stay in ``chat_tool_calls``). NULL until the first record_step.
    steps: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONB)
    # The finished turn's step / tool-call counts (``TurnOutcome.steps`` / ``tool_calls``), so the
    # stored-state ``turn.done`` does not have to recount them.
    step_count: Mapped[int | None] = mapped_column(Integer)
    tool_call_count: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    client_message_id: Mapped[str | None] = mapped_column(Text)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChatToolCall(Base):
    """``chat_tool_calls``: one tool call of one step of an assistant message.

    ``arguments`` / ``result`` / ``evidence`` are JSONB exactly as the model saw them (the result
    bounded by the registry's cap); ``label`` / ``summary`` are the short human line of the UI's
    activity list.
    """

    __tablename__ = "chat_tool_calls"
    __table_args__ = (
        # The /steps view of one answer: the calls by step (then insertion order).
        Index("ix_chat_tool_calls_message_id_step", "message_id", "step"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    message_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE")
    )
    step: Mapped[int] = mapped_column(Integer)
    call_id: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(Text)
    arguments: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    is_error: Mapped[bool] = mapped_column(Boolean, server_default="false")
    label: Mapped[str] = mapped_column(Text, server_default="")
    summary: Mapped[str] = mapped_column(Text, server_default="")
    duration_ms: Mapped[int] = mapped_column(Integer, server_default="0")
    # The call's index within its step (the model's call order): the display order.
    ordinal: Mapped[int] = mapped_column(Integer, server_default="0")


class ChatProposal(Base):
    """``chat_proposals``: a ``propose_note`` proposal of one turn, decided through the API only.

    ``note_updated_at_snapshot`` is the proposer's note ``updated_at`` at proposal time (NULL when
    they had no note): a confirm compares it with the current value and answers 409 on a mismatch,
    so a note edited meanwhile is never overwritten.
    """

    __tablename__ = "chat_proposals"
    __table_args__ = (
        # The pending proposals of a conversation (the detail view).
        Index("ix_chat_proposals_conversation_id", "conversation_id"),
        # The proposals about a paper (the paper page).
        Index("ix_chat_proposals_paper_id", "paper_id"),
        Index("ix_chat_proposals_message_id", "message_id"),
        Index("ix_chat_proposals_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("chat_conversations.id", ondelete="CASCADE")
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("chat_messages.id", ondelete="CASCADE")
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    paper_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("papers.id", ondelete="CASCADE"))
    mode: Mapped[ProposalMode] = mapped_column(chat_proposal_mode)
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[ProposalStatus] = mapped_column(
        chat_proposal_status, server_default=ProposalStatus.PENDING.value
    )
    note_updated_at_snapshot: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
