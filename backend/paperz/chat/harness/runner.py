"""The turn runner: one asyncio task per turn, the per-turn frame buffer, the cancellation
registry and the retention of finished turns.

- :meth:`Harness.start_turn` calls ``store.begin_turn``; a reused ``client_message_id`` returns
  the existing handle when the turn is in memory (waiting briefly for the creating call to
  register it), otherwise an ephemeral handle replaying a ``turn.done`` with the stored status
  (never registered, so :meth:`Harness.attach` cannot serve a stale replay). A new turn runs as a
  task, decoupled from any reader.
- Frames go to a per-turn buffer with ``seq`` 1, 2, …; :meth:`TurnHandle.events` replays then
  follows, index-based over the live buffer so frames emitted while a reader is suspended are
  never lost, with a per-reader wake-up event. A reader of a finished turn whose ``after_seq``
  is past the end still gets the terminal frame. Finished turns stay attachable for
  :data:`FINISHED_TURN_RETENTION_S` seconds, then are dropped (no unbounded memory).
- :meth:`Harness.cancel` sets the in-process event and calls ``store.request_cancel`` (the user id
  is known from ``start_turn``); the loop also checks ``store.cancel_requested`` between steps, in
  case another API process received the Stop. :meth:`Harness.aclose` cancels the running turns
  (API shutdown, looping until no task is left, so a ``start_turn`` still awaiting ``begin_turn``
  is caught too); they end as ``cancelled``.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from time import monotonic
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.loop import FAILED_MESSAGE, run_turn
from paperz.contracts.chat import (
    ChatEvent,
    ChatHarness,
    ChatStore,
    ConversationRecord,
    ToolRegistry,
    TurnDone,
    TurnErrorFrame,
    TurnHandle,
    TurnOutcome,
    TurnStart,
    TurnStarted,
    TurnStatus,
)
from paperz.contracts.llm import ChatLlmClient, PromptRepo

__all__ = ["FINISHED_TURN_RETENTION_S", "Harness", "TurnHandleImpl"]

logger = logging.getLogger("paperz.chat.harness")

#: How long a finished turn stays attachable in this process (then it is dropped; the stored
#: message is the source of truth afterwards).
FINISHED_TURN_RETENTION_S = 600.0

_REAP_INTERVAL_S = 60.0

#: How long a duplicate ``start_turn`` waits for the creating call to register the running handle.
_DUPLICATE_WAIT_S = 2.0
_DUPLICATE_POLL_S = 0.02


class TurnHandleImpl:
    """One turn's frame buffer: ``events(after_seq)`` replays the buffered frames with
    ``seq > after_seq``, then follows the live ones until the turn ends. Implements the
    ``TurnHandle`` protocol structurally."""

    def __init__(self, turn_id: UUID) -> None:
        self.turn_id = turn_id
        self._frames: list[ChatEvent] = []
        self._waiters: list[asyncio.Event] = []
        self._done = False
        self._finished_at: float | None = None

    def emit(self, frame: ChatEvent) -> None:
        """Append one frame, stamping its ``seq`` (1, 2, … per turn), and wake every reader."""
        frame.seq = len(self._frames) + 1
        self._frames.append(frame)
        if isinstance(frame, TurnDone | TurnErrorFrame):
            self._done = True
            self._finished_at = monotonic()
        for waiter in self._waiters:
            waiter.set()

    @property
    def done(self) -> bool:
        return self._done

    @property
    def finished_at(self) -> float | None:
        return self._finished_at

    @property
    def frames(self) -> list[ChatEvent]:
        return list(self._frames)

    async def events(self, after_seq: int = 0) -> AsyncIterator[ChatEvent]:
        """Every frame with ``seq > after_seq``, then the live ones, until the turn ends. A
        reader of a finished turn whose ``after_seq`` is past the last frame still gets the
        terminal frame."""
        index = max(0, after_seq)
        if self._done and self._frames:
            # clamp so a late reader still receives the terminal frame
            index = min(index, len(self._frames) - 1)
        while True:
            while index < len(self._frames):
                frame = self._frames[index]
                index += 1
                yield frame
            if self._done:
                return
            waiter = asyncio.Event()
            self._waiters.append(waiter)
            if index < len(self._frames) or self._done:
                # emitted while we were registering: no need to wait
                self._waiters.remove(waiter)
                continue
            try:
                await waiter.wait()
            finally:
                if waiter in self._waiters:
                    self._waiters.remove(waiter)


class Harness(ChatHarness):
    """The :class:`~paperz.contracts.chat.ChatHarness` the API runs turns on: one task per turn,
    in-memory frame buffers, cancellation."""

    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession],
        llm: ChatLlmClient,
        registry: ToolRegistry,
        store: ChatStore,
        prompts: PromptRepo,
    ) -> None:
        self._sessionmaker = sessionmaker
        self._llm = llm
        self._registry = registry
        self._store = store
        self._prompts = prompts
        self._handles: dict[UUID, TurnHandleImpl] = {}
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._cancel_events: dict[UUID, asyncio.Event] = {}
        self._turn_users: dict[UUID, UUID] = {}
        self._reaper: asyncio.Task[None] | None = None
        self._closed = False

    async def start_turn(
        self,
        *,
        conversation: ConversationRecord,
        user_id: UUID,
        content: str,
        client_message_id: str,
    ) -> TurnHandle:
        if self._closed:
            raise RuntimeError("the chat harness is closed")
        self._evict_expired()
        start = await self._store.begin_turn(
            conversation_id=conversation.id,
            user_id=user_id,
            content=content,
            client_message_id=client_message_id,
        )
        if self._closed:
            # aclose ran while begin_turn was awaited: never start a task now, end the turn
            # as cancelled so it does not stay running
            if start.created:
                await self._finish_cancelled_now(start)
            raise RuntimeError("the chat harness is closed")
        handle = self._handles.get(start.turn_id)
        if handle is not None:
            return handle
        if not start.created:
            # a duplicate of a turn this process is creating (its begin_turn may still be
            # awaited) or of one running elsewhere: wait briefly for the creating call to
            # register the handle, then replay the stored end on an ephemeral handle (never
            # registered, so attach() cannot serve a stale replay)
            if start.status is TurnStatus.RUNNING:
                waited = 0.0
                while waited < _DUPLICATE_WAIT_S:
                    await asyncio.sleep(_DUPLICATE_POLL_S)
                    waited += _DUPLICATE_POLL_S
                    handle = self._handles.get(start.turn_id)
                    if handle is not None:
                        return handle
            handle = TurnHandleImpl(start.turn_id)
            handle.emit(
                TurnDone(
                    seq=0,
                    turn_id=start.turn_id,
                    status=start.status,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    steps=0,
                    tool_calls=0,
                )
            )
            return handle
        handle = TurnHandleImpl(start.turn_id)
        self._handles[start.turn_id] = handle
        self._turn_users[start.turn_id] = user_id
        self._ensure_reaper()
        handle.emit(
            TurnStarted(
                seq=0,
                turn_id=start.turn_id,
                conversation_id=conversation.id,
                user_message_id=start.user_message_id,
                assistant_message_id=start.assistant_message_id,
            )
        )
        cancel_event = asyncio.Event()
        self._cancel_events[start.turn_id] = cancel_event
        task = asyncio.create_task(
            self._supervise(
                turn_id=start.turn_id,
                conversation=conversation,
                user_id=user_id,
                content=content,
                handle=handle,
                cancel_event=cancel_event,
            )
        )
        self._tasks[start.turn_id] = task
        return handle

    async def _finish_cancelled_now(self, start: "object") -> None:
        """Persist a turn created after :meth:`aclose` as cancelled (no task ever runs)."""
        assert isinstance(start, TurnStart)
        await self._store.finish_turn(
            turn_id=start.turn_id,
            outcome=TurnOutcome(status=TurnStatus.CANCELLED, content_md=""),
        )

    async def _supervise(
        self,
        *,
        turn_id: UUID,
        conversation: ConversationRecord,
        user_id: UUID,
        content: str,
        handle: TurnHandleImpl,
        cancel_event: asyncio.Event,
    ) -> None:
        try:
            await run_turn(
                sessionmaker=self._sessionmaker,
                llm=self._llm,
                registry=self._registry,
                store=self._store,
                prompts=self._prompts,
                conversation=conversation,
                user_id=user_id,
                content=content,
                turn_id=turn_id,
                sink=handle,
                cancel_event=cancel_event,
            )
        except Exception:
            # last resort only: run_turn ends the model's and its own expected failures itself
            logger.exception("chat turn %s crashed", turn_id)
            if not handle.done:
                try:
                    await self._store.finish_turn(
                        turn_id=turn_id,
                        outcome=TurnOutcome(status=TurnStatus.FAILED, content_md=""),
                    )
                except Exception:
                    logger.exception("chat turn %s: could not persist the failure", turn_id)
                handle.emit(TurnErrorFrame(seq=0, turn_id=turn_id, message=FAILED_MESSAGE))
                handle.emit(
                    TurnDone(
                        seq=0,
                        turn_id=turn_id,
                        status=TurnStatus.FAILED,
                        input_tokens=0,
                        output_tokens=0,
                        cost_usd=0.0,
                        steps=0,
                        tool_calls=0,
                    )
                )
        finally:
            self._tasks.pop(turn_id, None)
            self._cancel_events.pop(turn_id, None)

    def attach(self, turn_id: UUID) -> TurnHandle | None:
        self._evict_expired()
        return self._handles.get(turn_id)

    async def cancel(self, turn_id: UUID) -> None:
        event = self._cancel_events.get(turn_id)
        if event is not None:
            event.set()
        user_id = self._turn_users.get(turn_id)
        if user_id is not None:
            await self._store.request_cancel(turn_id, user_id=user_id)

    async def aclose(self) -> None:
        """Cancel the running turns (API shutdown): they are stored as ``cancelled``. Loops
        until no task is left, so a ``start_turn`` still awaiting ``begin_turn`` is caught too;
        tasks that finished without their ``finally`` are dropped on each pass."""
        self._closed = True
        while self._tasks:
            for turn_id, task in list(self._tasks.items()):
                if task.done():
                    self._tasks.pop(turn_id, None)
            pending = [task for task in self._tasks.values() if not task.done()]
            if not pending:
                break
            for turn_id, task in list(self._tasks.items()):
                if task.done():
                    continue
                event = self._cancel_events.get(turn_id)
                if event is not None:
                    event.set()
                user_id = self._turn_users.get(turn_id)
                if user_id is not None:
                    try:
                        await self._store.request_cancel(turn_id, user_id=user_id)
                    except Exception:
                        logger.exception("chat turn %s: could not request the cancel", turn_id)
            await asyncio.gather(*pending, return_exceptions=True)
        if self._reaper is not None:
            self._reaper.cancel()
            await asyncio.gather(self._reaper, return_exceptions=True)
            self._reaper = None

    def _ensure_reaper(self) -> None:
        if self._reaper is None and not self._closed:
            self._reaper = asyncio.create_task(self._reap_loop())

    async def _reap_loop(self) -> None:
        while not self._closed:
            await asyncio.sleep(_REAP_INTERVAL_S)
            if self._closed:
                return
            self._evict_expired()

    def _evict_expired(self) -> None:
        now = monotonic()
        for turn_id, handle in list(self._handles.items()):
            if (
                handle.done
                and handle.finished_at is not None
                and now - handle.finished_at > FINISHED_TURN_RETENTION_S
            ):
                del self._handles[turn_id]
                self._turn_users.pop(turn_id, None)
