"""Chat API schemas (sprint 7): conversations, messages, tool activity, citations, note proposals,
and the SSE frames (``paperz.contracts.chat.ChatEvent``) of a streaming turn."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.chat import (
    MAX_PROPOSAL_CHARS,
    MAX_USER_MESSAGE_CHARS,
    ChatEvent,
    ChatScope,
    CitationsFrame,
    CitationStatus,
    ProposalFrame,
    ProposalMode,
    ProposalStatus,
    TextDeltaFrame,
    ToolFinished,
    ToolStarted,
    TurnDone,
    TurnErrorFrame,
    TurnStarted,
    TurnStatus,
)
from paperz.schemas.papers import PaperListItem, PaperNote

__all__ = [
    "ChatCitationOut",
    "ChatConversationCreate",
    "ChatConversationDetail",
    "ChatConversationListResponse",
    "ChatConversationOut",
    "ChatConversationUpdate",
    "ChatEvent",
    "ChatEventEnvelope",
    "ChatMessageCreate",
    "ChatMessageOut",
    "ChatProposalDecision",
    "ChatProposalOut",
    "ChatStepsResponse",
    "ChatToolCallOut",
    "CitationsFrame",
    "ProposalConfirm",
    "ProposalFrame",
    "TextDeltaFrame",
    "ToolActivityOut",
    "ToolFinished",
    "ToolStarted",
    "TurnDone",
    "TurnErrorFrame",
    "TurnStarted",
]


class ChatConversationOut(BaseModel):
    """A conversation of the caller, as listed."""

    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    scope: ChatScope
    paper: PaperListItem | None = None
    """The paper of a ``paper`` conversation (``None`` for the library, or once deleted)."""
    title: str
    """The first user message, truncated (no model call)."""
    created_at: datetime
    updated_at: datetime
    last_message_preview: str | None = None
    total_cost_usd: float = 0.0
    message_count: int = 0


class ChatConversationListResponse(BaseModel):
    items: list[ChatConversationOut]
    next_cursor: str | None = None


class ChatConversationCreate(BaseModel):
    """``POST /chat/conversations``: ``paper_id`` is required for the ``paper`` scope and must be
    a library paper; it must be absent for ``library``."""

    scope: ChatScope
    paper_id: UUID | None = None


class ChatConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ChatCitationOut(BaseModel):
    """How the UI renders one ``[@key, p. N]`` of an answer (rule: checked against the evidence
    the tools returned)."""

    citation_key: str
    paper_id: UUID | None = None
    page_from: int | None = None
    page_to: int | None = None
    status: CitationStatus


class ToolActivityOut(BaseModel):
    """One tool call of an answer, as a short human line."""

    call_id: str
    name: str
    label: str
    """"Searched your library for 'masking ratio'"."""
    summary: str
    """"8 passages"."""
    is_error: bool = False
    duration_ms: int = 0


class ChatMessageOut(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)

    id: UUID
    turn_id: UUID
    role: str
    """``user`` or ``assistant``."""
    content_md: str
    status: TurnStatus | None = None
    """The turn's status, on assistant messages."""
    citations: dict[str, ChatCitationOut] = Field(default_factory=dict)
    """Keyed by the citation as written (``"@devlin2019bert, p. 4"``)."""
    tool_activity: list[ToolActivityOut] = Field(default_factory=list)
    cost_usd: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    created_at: datetime


class ChatProposalOut(BaseModel):
    id: UUID
    paper: PaperListItem
    mode: ProposalMode
    text: str
    status: ProposalStatus
    created_at: datetime


class ChatConversationDetail(BaseModel):
    conversation: ChatConversationOut
    messages: list[ChatMessageOut]
    pending_proposals: list[ChatProposalOut] = Field(default_factory=list)
    running_turn_id: UUID | None = None
    """A turn still running: re-attach with ``GET /chat/turns/{id}/events?after_seq=``."""


class ChatMessageCreate(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_USER_MESSAGE_CHARS)
    client_message_id: str = Field(min_length=8, max_length=64)
    """A client-generated id (UUID): the same id never runs two turns."""


class ChatToolCallOut(BaseModel):
    """One tool call with its arguments and the bounded result the model saw (``/steps``)."""

    step: int
    call_id: str
    name: str
    arguments: dict[str, object]
    result: dict[str, object]
    is_error: bool
    duration_ms: int


class ChatStepsResponse(BaseModel):
    message_id: UUID
    tool_calls: list[ChatToolCallOut]


class ProposalConfirm(BaseModel):
    """``POST /chat/proposals/{id}/confirm``: ``text`` replaces the proposed text (the user's
    edit) when given."""

    text: str | None = Field(default=None, max_length=MAX_PROPOSAL_CHARS)


class ChatProposalDecision(BaseModel):
    proposal: ChatProposalOut
    note: PaperNote | None = None
    """The caller's note after a confirm."""


class ChatEventEnvelope(BaseModel):
    """One SSE frame of a turn's stream: ``event:`` is ``data.type``, ``id:`` is ``data.seq``."""

    id: str
    event: str
    data: ChatEvent
