"""Chat (sprint 7): conversations with one paper or the library, streamed turns, note proposals.

The routes and their models are the frozen contract of sprint 7 (``planning`` C0); lane C3
implements them on top of ``paperz.chat`` (store, queries, harness). All routes act on the
caller's own conversations (another user's: 404). A turn runs as a task decoupled from the HTTP
stream: ``POST .../messages`` streams its frames, ``GET /chat/turns/{id}/events?after_seq=``
re-attaches, ``POST /chat/turns/{id}/cancel`` stops it.

Wiring: :func:`get_chat_store` and :func:`get_chat_harness` build lazily on first use and cache
on ``app.state`` (the :func:`paperz.api.search.get_llm_client` pattern) — the harness and
registry factories raise ``NotImplementedError`` until lanes C1/C2 merge, so they are never built
at app startup. Tests override both dependencies (``InMemoryChatStore`` / ``FakeChatHarness``,
or a ``PgChatStore`` on the test connection).

Rule 6 (no session while streaming): the two streaming routes take the request session, do their
ownership checks (and the stale-turn sweep) with it, then ``await session.close()`` **before**
returning the ``EventSourceResponse``, so no pooled connection sits idle in a transaction while
the turn streams.

Stale turns: a turn that is still ``running``, is not in this process and is older than its
wall-time budget plus :data:`STALE_TURN_GRACE_S` is finalized as ``failed`` (partial text kept)
through a conditional UPDATE — in the not-local branches of detail / re-attach / cancel, and in a
sweep when the harness is first built.

SSE: each frame is ``{id: seq, event: type, data: json}`` of a
:class:`~paperz.contracts.chat.ChatEvent`, with a comment keep-alive when no frame arrives for
:data:`CHAT_KEEP_ALIVE_INTERVAL_S`.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sse_starlette import EventSourceResponse

from paperz.auth.deps import CurrentUser
from paperz.chat import queries
from paperz.chat.queries import InvalidCursor
from paperz.contracts.chat import (
    BUDGETS,
    ChatEvent,
    ChatHarness,
    ChatScope,
    ChatStore,
    ProposalMode,
    ProposalStatus,
    TurnDone,
    TurnHandle,
    TurnStatus,
)
from paperz.contracts.llm import ChatLlmClient
from paperz.core.db import get_session
from paperz.models.chat import ChatConversation, ChatMessage, ChatProposal
from paperz.models.papers import Paper
from paperz.notes import service as notes_service
from paperz.notes.service import NotesError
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
    ChatToolCallOut,
    ProposalConfirm,
)
from paperz.schemas.papers import MAX_NOTE_MD_CHARS, PaperNote, PaperNoteUpdate

router = APIRouter(tags=["chat"])

logger = logging.getLogger("paperz.api.chat")

CHAT_KEEP_ALIVE_INTERVAL_S = 15.0
"""Keep-alive cadence of the chat SSE streams (a comment frame when no event arrives)."""

STALE_TURN_GRACE_S = 60.0
"""Grace beyond a turn's wall-time budget before a not-locally-running turn is stale."""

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


# --- wiring (lazy, cached on app.state) ---------------------------------------------------


async def get_chat_store(request: Request) -> ChatStore:
    """The app's chat store, built once per app and cached on ``app.state``. Tests override this
    dependency with :class:`paperz.contracts.fakes.InMemoryChatStore`."""
    store: ChatStore | None = getattr(request.app.state, "chat_store", None)
    if store is None:
        # Lazy import: the store must not load at API startup beyond its models.
        from paperz.chat.store import build_chat_store

        store = build_chat_store(request.app.state.sessionmaker)
        request.app.state.chat_store = store
    return store


async def get_chat_harness(
    request: Request, store: Annotated[ChatStore, Depends(get_chat_store)]
) -> ChatHarness:
    """The app's chat harness, built once per app and cached on ``app.state`` — never at startup:
    the registry/harness factories raise ``NotImplementedError`` until lanes C1/C2 merge. It gets
    the store, :func:`paperz.chat.tools.build_tool_registry`, the app's LLM client as a
    ``ChatLlmClient`` and a :class:`paperz.llm.pg_repos.PgPromptRepo`. Once built, one sweep
    finalizes the turns a crashed process left running. Tests override this dependency with
    :class:`paperz.contracts.fakes.FakeChatHarness`."""
    harness: ChatHarness | None = getattr(request.app.state, "chat_harness", None)
    if harness is None:
        from paperz.api.search import get_llm_client
        from paperz.chat.harness import build_chat_harness
        from paperz.chat.tools import build_tool_registry
        from paperz.llm.pg_repos import PgPromptRepo

        harness = build_chat_harness(
            sessionmaker=request.app.state.sessionmaker,
            llm=cast(ChatLlmClient, await get_llm_client(request)),
            registry=build_tool_registry(),
            store=store,
            prompts=PgPromptRepo(request.app.state.sessionmaker),
        )
        request.app.state.chat_harness = harness
        try:
            await sweep_stale_turns(request.app.state.sessionmaker, harness)
        except Exception:
            logger.warning("stale-turn sweep failed", exc_info=True)
    return harness


# --- stale turns ---------------------------------------------------------------------------


def is_turn_stale(scope: ChatScope, created_at: datetime, *, now: datetime) -> bool:
    """A running turn is stale when it is older than its wall-time budget plus the grace period
    (its owning process is gone; never finalize a younger turn — another process may own it)."""
    budget_s = BUDGETS[ChatScope(scope)].max_turn_seconds + STALE_TURN_GRACE_S
    return now - created_at >= timedelta(seconds=budget_s)


async def sweep_stale_turns(
    sessionmaker: async_sessionmaker[AsyncSession],
    harness: ChatHarness,
    *,
    now: datetime | None = None,
) -> int:
    """Finalize every running turn that is not in this process and is stale (see
    :func:`is_turn_stale`). Returns how many turns were finalized."""
    now = now or datetime.now(UTC)
    finalized = 0
    async with sessionmaker.begin() as session:
        rows = (
            await session.execute(
                select(ChatMessage, ChatConversation)
                .join(ChatConversation, ChatMessage.conversation_id == ChatConversation.id)
                .where(ChatMessage.role == "assistant", ChatMessage.status == TurnStatus.RUNNING)
            )
        ).all()
        for message, conversation in rows:
            if harness.attach(message.turn_id) is not None:
                continue  # local: its owner process handles it
            if is_turn_stale(conversation.scope, message.created_at, now=now) and (
                await queries.finalize_turn_failed(session, message.turn_id)
            ):
                finalized += 1
    return finalized


async def _finalize_stale_turn(
    session: AsyncSession,
    harness: ChatHarness | None,
    turn: "tuple[ChatMessage, ChatConversation]",
    *,
    now: datetime | None = None,
) -> bool:
    """Finalize the turn as ``failed`` when it is running, not in this process and stale.
    ``harness=None`` means no harness is built here, so no turn is local. Returns whether a row
    was finalized (the caller commits)."""
    message, conversation = turn
    if message.status is not TurnStatus.RUNNING:
        return False
    if harness is not None and harness.attach(message.turn_id) is not None:
        return False  # local: its owner process handles it
    now = now or datetime.now(UTC)
    if not is_turn_stale(conversation.scope, message.created_at, now=now):
        return False
    return await queries.finalize_turn_failed(session, message.turn_id)


# --- SSE plumbing --------------------------------------------------------------------------


async def _pump_events(
    handle: TurnHandle, after_seq: int, queue: "asyncio.Queue[ChatEvent | None]"
) -> None:
    """Forward the turn's frames into the queue; ``None`` ends the stream."""
    try:
        async for frame in handle.events(after_seq):
            await queue.put(frame)
    except Exception:
        logger.warning("chat turn %s event stream failed", handle.turn_id, exc_info=True)
    finally:
        await queue.put(None)


async def _sse_frames(handle: TurnHandle, *, after_seq: int) -> AsyncIterator[dict[str, str]]:
    """The SSE frames of a turn: every event after ``after_seq``, then the live ones, with a
    keep-alive comment while waiting."""
    queue: asyncio.Queue[ChatEvent | None] = asyncio.Queue()
    task = asyncio.create_task(_pump_events(handle, after_seq, queue))
    try:
        while True:
            try:
                frame = await asyncio.wait_for(queue.get(), timeout=CHAT_KEEP_ALIVE_INTERVAL_S)
            except TimeoutError:
                yield {"comment": "keep-alive"}
                continue
            if frame is None:
                return
            yield {"id": str(frame.seq), "event": frame.type, "data": frame.model_dump_json()}
    finally:
        task.cancel()


async def _single_frame(frame: ChatEvent) -> AsyncIterator[dict[str, str]]:
    yield {"id": str(frame.seq), "event": frame.type, "data": frame.model_dump_json()}


def _not_found(detail: str) -> HTTPException:
    return HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail=detail)


# --- conversations -----------------------------------------------------------------------


@router.get("/chat/conversations", response_model=ChatConversationListResponse)
async def list_conversations(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    scope: ChatScope | None = None,
    paper_id: UUID | None = None,
    cursor: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
) -> ChatConversationListResponse:
    """The caller's conversations, most recently updated first (filter by scope or paper)."""
    try:
        after = None if cursor is None else queries.decode_conversation_cursor(cursor)
    except InvalidCursor:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    rows, next_cursor = await queries.list_conversations(
        session, user_id=user.id, scope=scope, paper_id=paper_id, after=after, limit=limit
    )
    items = await queries.conversation_list_items(session, rows)
    return ChatConversationListResponse(items=items, next_cursor=next_cursor)


@router.post(
    "/chat/conversations",
    response_model=ChatConversationOut,
    status_code=http_status.HTTP_201_CREATED,
)
async def create_conversation(
    body: ChatConversationCreate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[ChatStore, Depends(get_chat_store)],
) -> ChatConversationOut:
    # A ``paper`` scope needs a library paper (404 when unknown, 409 ``not_in_library`` for a
    # reference, 422 without ``paper_id``); a ``library`` scope takes no ``paper_id`` (422).
    paper_id = body.paper_id
    if body.scope is ChatScope.PAPER:
        if paper_id is None:
            raise HTTPException(
                status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="paper_id is required for the paper scope",
            )
        paper = await session.get(Paper, paper_id)
        if paper is None:
            raise _not_found("paper not found")
        if not paper.in_library:
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail="not_in_library")
    elif paper_id is not None:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="paper_id must be absent for the library scope",
        )
    record = await store.create_conversation(user_id=user.id, scope=body.scope, paper_id=paper_id)
    row = await queries.get_owned_conversation(session, record.id, user.id)
    if row is None:
        raise _not_found("conversation not found")
    items = await queries.conversation_list_items(session, [row])
    await session.commit()  # release the request session's read transaction
    return items[0]


@router.get("/chat/conversations/{conversation_id}", response_model=ChatConversationDetail)
async def get_conversation(
    conversation_id: UUID,
    user: CurrentUser,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChatConversationDetail:
    # The messages with their tool activity and citations, the pending proposals and the running
    # turn id; 404 for another user's conversation. The harness is used only if already built (the
    # detail page must not build the LLM client/registry — the sweep runs when send_message first
    # builds it); with no harness no turn is local.
    row = await queries.get_owned_conversation(session, conversation_id, user.id)
    if row is None:
        raise _not_found("conversation not found")
    running = await queries.running_turn_id(session, row.id)
    if running is not None:
        turn = await queries.get_owned_turn(session, running, user.id)
        harness: ChatHarness | None = getattr(request.app.state, "chat_harness", None)
        if turn is not None and await _finalize_stale_turn(session, harness, turn):
            await session.commit()  # a stale running turn (crashed process) is finalized as failed
    return await queries.conversation_detail(session, row)


@router.patch("/chat/conversations/{conversation_id}", response_model=ChatConversationOut)
async def rename_conversation(
    conversation_id: UUID,
    body: ChatConversationUpdate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChatConversationOut:
    # Rename; 404 for another user's conversation. Commits in the route.
    row = await queries.get_owned_conversation(session, conversation_id, user.id)
    if row is None:
        raise _not_found("conversation not found")
    await queries.update_conversation_title(session, row, body.title)
    items = await queries.conversation_list_items(session, [row])
    await session.commit()
    return items[0]


@router.delete("/chat/conversations/{conversation_id}", status_code=http_status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: UUID,
    user: CurrentUser,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[ChatStore, Depends(get_chat_store)],
) -> None:
    # Delete (messages, tool calls and proposals cascade; 404 for another user's); a turn still
    # running is cancelled first. The harness is used only if already built (never built just to
    # delete). Commits in the route.
    row = await queries.get_owned_conversation(session, conversation_id, user.id)
    if row is None:
        raise _not_found("conversation not found")
    conversation_id_value = row.id
    running = await queries.running_turn_id(session, row.id)
    if running is not None:
        await store.request_cancel(running, user_id=user.id)
        harness: ChatHarness | None = getattr(request.app.state, "chat_harness", None)
        if harness is not None and harness.attach(running) is not None:
            # release the read transaction before waiting on harness.cancel
            await session.close()
            await harness.cancel(running)
    await queries.delete_conversation(session, conversation_id_value)
    await session.commit()


# --- turns (SSE) ---------------------------------------------------------------------------


@router.post(
    "/chat/conversations/{conversation_id}/messages",
    response_class=EventSourceResponse,
    responses=_SSE_RESPONSES,
)
async def send_message(
    conversation_id: UUID,
    body: ChatMessageCreate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[ChatStore, Depends(get_chat_store)],
    harness: Annotated[ChatHarness, Depends(get_chat_harness)],
) -> EventSourceResponse:
    """Start a turn (or re-attach to the turn of a reused ``client_message_id``) and stream
    its frames."""
    conversation = await store.get_conversation(conversation_id, user_id=user.id)
    if conversation is None:
        raise _not_found("conversation not found")
    # A paper-scope conversation whose paper left the library (or was deleted) cannot take new
    # turns: 409 like the create route.
    if conversation.scope is ChatScope.PAPER:
        paper = (
            await session.get(Paper, conversation.paper_id)
            if conversation.paper_id is not None
            else None
        )
        if paper is None or not paper.in_library:
            raise HTTPException(status_code=http_status.HTTP_409_CONFLICT, detail="not_in_library")
    # Rule 6: no request session is held while the turn streams — close it before returning.
    await session.close()
    handle = await harness.start_turn(
        conversation=conversation,
        user_id=user.id,
        content=body.content,
        client_message_id=body.client_message_id,
    )
    return EventSourceResponse(_sse_frames(handle, after_seq=0), ping=0)


@router.get(
    "/chat/turns/{turn_id}/events",
    response_class=EventSourceResponse,
    responses=_SSE_RESPONSES,
)
async def turn_events(
    turn_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    harness: Annotated[ChatHarness, Depends(get_chat_harness)],
    after_seq: int = Query(default=0, ge=0),
) -> EventSourceResponse:
    """Re-attach to a running turn: the frames after ``after_seq``, then the live ones."""
    turn = await queries.get_owned_turn(session, turn_id, user.id)
    if turn is None:
        raise _not_found("turn not found")
    message, _conversation = turn
    if message.status is TurnStatus.RUNNING and await _finalize_stale_turn(session, harness, turn):
        await session.commit()  # a stale running turn (crashed process) is finalized as failed
        turn = await queries.get_owned_turn(session, turn_id, user.id)
        if turn is None:
            raise _not_found("turn not found")
        message = turn[0]
    # Rule 6: no request session is held while the stream runs.
    await session.close()
    handle = harness.attach(turn_id)
    if handle is not None:
        return EventSourceResponse(_sse_frames(handle, after_seq=after_seq), ping=0)
    # Not in this process: the stored state answers with a single turn.done.
    frame = TurnDone(
        seq=after_seq + 1,
        turn_id=turn_id,
        status=TurnStatus(message.status) if message.status else TurnStatus.RUNNING,
        input_tokens=message.input_tokens or 0,
        output_tokens=message.output_tokens or 0,
        cost_usd=float(message.cost_usd or 0),
        steps=message.step_count or 0,
        tool_calls=message.tool_call_count or 0,
    )
    return EventSourceResponse(_single_frame(frame), ping=0)


@router.post("/chat/turns/{turn_id}/cancel", status_code=http_status.HTTP_202_ACCEPTED)
async def cancel_turn(
    turn_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    store: Annotated[ChatStore, Depends(get_chat_store)],
    harness: Annotated[ChatHarness, Depends(get_chat_harness)],
) -> None:
    # Stop the caller's turn (202; 404 only when the turn does not exist or is another user's —
    # a finished turn of the caller is also 202, a no-op). Local turns are cancelled in-process;
    # otherwise the store marks them (the owning process picks it up) or, when the turn is stale
    # (its process is gone), they are finalized as failed here.
    turn = await queries.get_owned_turn(session, turn_id, user.id)
    if turn is None:
        raise _not_found("turn not found")
    message, _conversation = turn
    if message.status is TurnStatus.RUNNING:
        if harness.attach(turn_id) is not None:
            await session.close()  # release the read transaction before waiting on cancel
            if await store.request_cancel(turn_id, user_id=user.id):
                await harness.cancel(turn_id)
        elif await _finalize_stale_turn(session, harness, turn):
            await session.commit()
        else:
            await store.request_cancel(turn_id, user_id=user.id)


# --- steps and proposals -------------------------------------------------------------------


@router.get("/chat/messages/{message_id}/steps", response_model=ChatStepsResponse)
async def message_steps(
    message_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChatStepsResponse:
    """The tool calls of an assistant message, with arguments and the bounded results."""
    message = await queries.get_owned_message(session, message_id, user.id)
    if message is None:
        raise _not_found("message not found")
    calls = await queries.tool_calls_for_message(session, message.id)
    return ChatStepsResponse(
        message_id=message.id,
        tool_calls=[
            ChatToolCallOut(
                step=call.step,
                call_id=call.call_id,
                name=call.tool_name,
                arguments=call.arguments,
                result=call.result,
                is_error=call.is_error,
                duration_ms=call.duration_ms,
            )
            for call in calls
        ],
    )


async def _own_proposal_or_404(
    session: AsyncSession, proposal_id: UUID, user_id: UUID, *, for_update: bool = False
) -> ChatProposal:
    if for_update:
        proposal = await queries.get_owned_proposal_for_update(session, proposal_id, user_id)
    else:
        proposal = await queries.get_owned_proposal(session, proposal_id, user_id)
    if proposal is None:
        raise _not_found("proposal not found")
    return proposal


@router.post("/chat/proposals/{proposal_id}/confirm", response_model=ChatProposalDecision)
async def confirm_proposal(
    proposal_id: UUID,
    body: ProposalConfirm,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChatProposalDecision:
    """Write the proposed (or edited) text to the caller's note on the paper. 409 when the note
    changed since the proposal was made (the note is never overwritten silently)."""
    # Lock order (deadlock-safe against a paper delete, which cascades note row -> proposal
    # rows): read the proposal unlocked for the (user, paper) pair, take the note-pair advisory
    # lock, lock the note row, and only then lock the proposal row and re-check its status.
    proposal = await _own_proposal_or_404(session, proposal_id, user.id)
    paper_id = proposal.paper_id
    try:
        await queries.lock_note_pair(session, user.id, paper_id)
        note_row = await queries.lock_note_row(session, user.id, paper_id)
        proposal = await _own_proposal_or_404(session, proposal_id, user.id, for_update=True)
    except OperationalError as exc:
        if exc.orig is not None and "deadlock" in str(exc.orig).lower():
            raise HTTPException(
                status_code=http_status.HTTP_409_CONFLICT, detail="try again"
            ) from None
        raise
    if proposal.status is ProposalStatus.CONFIRMED:
        note = await _current_note(session, paper_id, user.id)
        return ChatProposalDecision(
            proposal=await queries.proposal_out(session, proposal), note=note
        )
    if proposal.status is ProposalStatus.REJECTED:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT, detail="proposal already rejected"
        )

    # The note row is locked: compare the snapshot against the current value, so a note edited
    # during the confirm is seen (409) and never overwritten.
    current = note_row.updated_at if note_row is not None else None
    if current != proposal.note_updated_at_snapshot:
        note = PaperNote(note_md=note_row.note_md if note_row else None, updated_at=current)
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={
                "error": "note_changed_since_proposal",
                "note": note.model_dump(mode="json"),
            },
        )

    text = body.text if body.text is not None else proposal.text
    existing = note_row.note_md if note_row is not None else None
    if proposal.mode is ProposalMode.APPEND and existing:
        new_note = f"{existing}\n\n{text}"
    else:
        new_note = text
    if len(new_note) > MAX_NOTE_MD_CHARS:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"note_md exceeds {MAX_NOTE_MD_CHARS} characters",
        )
    try:
        note = await notes_service.upsert_note(
            session, paper_id, user.id, PaperNoteUpdate(note_md=new_note)
        )
        await queries.set_proposal_decided(session, proposal, ProposalStatus.CONFIRMED)
        await session.flush()
    except IntegrityError:
        # A concurrent write inserted the note row first: the confirm loses, 409 — never a 500.
        # Re-read the current note and answer with the same body shape as the snapshot 409.
        await session.rollback()
        note = await _current_note(session, paper_id, user.id)
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={
                "error": "note_changed_since_proposal",
                "note": note.model_dump(mode="json"),
            },
        ) from None
    except NotesError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
    decision = ChatProposalDecision(
        proposal=await queries.proposal_out(session, proposal), note=note
    )
    await session.commit()
    return decision


@router.post("/chat/proposals/{proposal_id}/reject", response_model=ChatProposalDecision)
async def reject_proposal(
    proposal_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ChatProposalDecision:
    # Dismiss the proposal without writing anything (409 when already confirmed); idempotent.
    # The proposal row is locked so a racing confirm sees REJECTED. Commits in the route.
    proposal = await _own_proposal_or_404(session, proposal_id, user.id, for_update=True)
    if proposal.status is ProposalStatus.CONFIRMED:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT, detail="proposal already confirmed"
        )
    if proposal.status is ProposalStatus.REJECTED:
        return ChatProposalDecision(
            proposal=await queries.proposal_out(session, proposal), note=None
        )
    await queries.set_proposal_decided(session, proposal, ProposalStatus.REJECTED)
    decision = ChatProposalDecision(
        proposal=await queries.proposal_out(session, proposal), note=None
    )
    await session.commit()
    return decision


async def _current_note(session: AsyncSession, paper_id: UUID, user_id: UUID) -> PaperNote:
    try:
        return await notes_service.get_note(session, paper_id, user_id)
    except NotesError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None
