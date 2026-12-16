"""Chat (sprint 7): conversations with one paper or the library, streamed turns, note proposals.

The routes and their models are the frozen contract of sprint 7 (``planning`` C0); lane C3
implements them on top of ``paperz.chat`` (store, harness). Until then every route answers 501.
All routes act on the caller's own conversations (another user's: 404). A turn runs as a task
decoupled from the HTTP stream: ``POST .../messages`` streams its frames, ``GET
/chat/turns/{id}/events?after_seq=`` re-attaches, ``POST /chat/turns/{id}/cancel`` stops it.
"""

from typing import NoReturn
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http_status
from sse_starlette import EventSourceResponse

from paperz.auth.deps import CurrentUser
from paperz.contracts.chat import ChatScope
from paperz.schemas.chat import (
    ChatConversationCreate,
    ChatConversationDetail,
    ChatConversationListResponse,
    ChatConversationOut,
    ChatConversationUpdate,
    ChatEventEnvelope,
    ChatMessageCreate,
    ChatProposalDecision,
    ChatStepsResponse,
    ProposalConfirm,
)

router = APIRouter(tags=["chat"])

_SSE_RESPONSES: dict[int | str, dict[str, object]] = {
    200: {
        "model": ChatEventEnvelope,
        "description": (
            "Server-sent events (`text/event-stream`). Each frame is a `ChatEventEnvelope`: "
            "`event:` is `data.type`, `id:` is `data.seq`; the last frame is `turn.done` or "
            "`turn.error`."
        ),
    }
}


def _not_implemented() -> NoReturn:
    raise HTTPException(
        status_code=http_status.HTTP_501_NOT_IMPLEMENTED,
        detail="chat is not implemented yet (sprint 7)",
    )


@router.get("/chat/conversations", response_model=ChatConversationListResponse)
async def list_conversations(
    _user: CurrentUser,
    scope: ChatScope | None = None,
    paper_id: UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
) -> ChatConversationListResponse:
    """The caller's conversations, most recently updated first (filter by scope or paper)."""
    _not_implemented()


@router.post(
    "/chat/conversations",
    response_model=ChatConversationOut,
    status_code=http_status.HTTP_201_CREATED,
)
async def create_conversation(
    body: ChatConversationCreate, _user: CurrentUser
) -> ChatConversationOut:
    _not_implemented()


@router.get("/chat/conversations/{conversation_id}", response_model=ChatConversationDetail)
async def get_conversation(conversation_id: UUID, _user: CurrentUser) -> ChatConversationDetail:
    _not_implemented()


@router.patch("/chat/conversations/{conversation_id}", response_model=ChatConversationOut)
async def rename_conversation(
    conversation_id: UUID, body: ChatConversationUpdate, _user: CurrentUser
) -> ChatConversationOut:
    _not_implemented()


@router.delete("/chat/conversations/{conversation_id}", status_code=http_status.HTTP_204_NO_CONTENT)
async def delete_conversation(conversation_id: UUID, _user: CurrentUser) -> None:
    _not_implemented()


@router.post(
    "/chat/conversations/{conversation_id}/messages",
    response_class=EventSourceResponse,
    responses=_SSE_RESPONSES,
)
async def send_message(
    conversation_id: UUID, body: ChatMessageCreate, _user: CurrentUser
) -> EventSourceResponse:
    """Start a turn (or re-attach to the turn of a reused ``client_message_id``) and stream
    its frames."""
    _not_implemented()


@router.get(
    "/chat/turns/{turn_id}/events",
    response_class=EventSourceResponse,
    responses=_SSE_RESPONSES,
)
async def turn_events(
    turn_id: UUID, _user: CurrentUser, after_seq: int = Query(default=0, ge=0)
) -> EventSourceResponse:
    """Re-attach to a running turn: the frames after ``after_seq``, then the live ones."""
    _not_implemented()


@router.post("/chat/turns/{turn_id}/cancel", status_code=http_status.HTTP_202_ACCEPTED)
async def cancel_turn(turn_id: UUID, _user: CurrentUser) -> None:
    _not_implemented()


@router.get("/chat/messages/{message_id}/steps", response_model=ChatStepsResponse)
async def message_steps(message_id: UUID, _user: CurrentUser) -> ChatStepsResponse:
    """The tool calls of an assistant message, with arguments and the bounded results."""
    _not_implemented()


@router.post("/chat/proposals/{proposal_id}/confirm", response_model=ChatProposalDecision)
async def confirm_proposal(
    proposal_id: UUID, body: ProposalConfirm, _user: CurrentUser
) -> ChatProposalDecision:
    """Write the proposed (or edited) text to the caller's note on the paper. 409 when the note
    changed since the proposal was made (the note is never overwritten silently)."""
    _not_implemented()


@router.post("/chat/proposals/{proposal_id}/reject", response_model=ChatProposalDecision)
async def reject_proposal(proposal_id: UUID, _user: CurrentUser) -> ChatProposalDecision:
    _not_implemented()
