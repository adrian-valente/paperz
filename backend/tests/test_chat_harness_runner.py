"""The turn runner's tests (lane C2): idempotent resubmission, re-attach with ``after_seq``,
several readers (including slow ones), the replay of a finished turn, retention and cancellation."""

import asyncio
import uuid
from typing import Any

import pytest

from paperz.chat.harness import runner as runner_module
from paperz.contracts.chat import (
    TextDeltaFrame,
    TurnDone,
    TurnStarted,
    TurnStatus,
)
from paperz.contracts.fakes import InMemoryChatStore
from paperz.contracts.llm import TextDelta
from tests.test_chat_harness_support import (
    USER_ID,
    collect,
    make_env,
    new_conversation,
    start_turn,
)


class _SlowBeginStore(InMemoryChatStore):
    """A store whose ``begin_turn`` pauses when the content marks the creating call, so a
    concurrent duplicate's ``begin_turn`` returns first."""

    def __init__(self, creating_content: str, pause: float) -> None:
        super().__init__()
        self._creating_content = creating_content
        self._pause = pause

    async def begin_turn(self, *, conversation_id, user_id, content, client_message_id):  # type: ignore[no-untyped-def]
        start = await super().begin_turn(
            conversation_id=conversation_id,
            user_id=user_id,
            content=content,
            client_message_id=client_message_id,
        )
        if content == self._creating_content:
            await asyncio.sleep(self._pause)  # the turn exists, but this call returns late
        return start


async def test_reused_client_message_id_returns_the_running_handle() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Slow "), 5.0, TextDelta("answer")])
    first = await start_turn(env, conversation, client_message_id="dup-1")
    second = await start_turn(env, conversation, client_message_id="dup-1")
    assert second is first
    async for frame in first.events():  # let the turn start streaming
        if isinstance(frame, TextDeltaFrame):
            break
    await env.harness.cancel(first.turn_id)
    frames = await collect(first)
    assert isinstance(frames[-1], TurnDone) and frames[-1].status is TurnStatus.CANCELLED
    assert len(env.llm.chat_calls) == 1  # one turn only


async def test_concurrent_duplicate_waits_for_the_creating_call() -> None:
    store = _SlowBeginStore(creating_content="the creating call", pause=0.3)
    env = make_env(store=store)
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Done.")])

    async def creator() -> Any:
        return await env.harness.start_turn(
            conversation=conversation,
            user_id=USER_ID,
            content="the creating call",
            client_message_id="same",
        )

    async def duplicate() -> Any:
        await asyncio.sleep(0.05)  # its begin_turn returns first (created=False, running)
        return await env.harness.start_turn(
            conversation=conversation,
            user_id=USER_ID,
            content="the duplicate",
            client_message_id="same",
        )

    handle_a, handle_b = await asyncio.gather(creator(), duplicate())
    assert handle_a is handle_b  # the duplicate got the running handle, not a replay
    frames = await collect(handle_a)
    assert isinstance(frames[-1], TurnDone) and frames[-1].status is TurnStatus.COMPLETED
    assert len(env.llm.chat_calls) == 1  # the turn ran exactly once
    # the replay handle of a duplicate is never registered
    assert env.harness.attach(handle_a.turn_id) is handle_a


async def test_reused_client_message_id_after_the_turn_finished_replays_turn_done() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Done.")])
    first = await start_turn(env, conversation, client_message_id="dup-2")
    frames = await collect(first)
    assert isinstance(frames[-1], TurnDone) and frames[-1].status is TurnStatus.COMPLETED
    # simulate the retention drop: the turn leaves this process's memory
    del env.harness._handles[first.turn_id]  # type: ignore[attr-defined]
    replay = await start_turn(env, conversation, client_message_id="dup-2")
    assert replay is not first
    assert env.harness.attach(first.turn_id) is None  # the replay handle was not registered
    replay_frames = await collect(replay)
    assert len(replay_frames) == 1
    assert isinstance(replay_frames[0], TurnDone)
    assert replay_frames[0].status is TurnStatus.COMPLETED
    assert replay_frames[0].seq == 1
    assert len(env.llm.chat_calls) == 1  # no second turn ran


async def test_events_replays_after_seq_and_several_readers_follow() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("One "), TextDelta("two "), TextDelta("three")])
    handle = await start_turn(env, conversation)
    full = await collect(handle)
    assert [f.seq for f in full] == list(range(1, len(full) + 1))
    tail = await collect(handle, after_seq=2)
    assert [f.seq for f in tail] == [f.seq for f in full if f.seq > 2]
    assert tail[-1] is full[-1]


async def test_slow_readers_do_not_lose_frames_emitted_while_suspended() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    words = [TextDelta(f"w{i} ") for i in range(8)]
    env.llm.script_chat([words[0], 0.05, *words[1:]])  # give the readers time to attach mid-turn
    handle = await start_turn(env, conversation)

    async def slow_reader() -> list[Any]:
        frames = []
        async for frame in handle.events():
            frames.append(frame)
            await asyncio.sleep(0.01)  # frames are emitted while this reader is suspended
        return frames

    async def yielding_reader() -> list[Any]:
        frames = []
        async for frame in handle.events():
            frames.append(frame)
            await asyncio.sleep(0)  # let other tasks run between frames
        return frames

    # the readers attach while the turn is still running
    slow_task = asyncio.create_task(slow_reader())
    yielding_task = asyncio.create_task(yielding_reader())
    full = await collect(handle)
    slow, yielding = await asyncio.gather(slow_task, yielding_task)
    for reader_frames in (slow, yielding, full):
        assert [f.seq for f in reader_frames] == [f.seq for f in full]
        assert isinstance(reader_frames[-1], TurnDone)


async def test_after_seq_past_the_end_of_a_finished_turn_still_gets_turn_done() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Hi.")])
    handle = await start_turn(env, conversation)
    full = await collect(handle)
    late = await collect(handle, after_seq=999)
    assert len(late) == 1 and late[0] is full[-1]
    assert isinstance(late[0], TurnDone)
    at_end = await collect(handle, after_seq=len(full))
    assert [f.seq for f in at_end] == [full[-1].seq]
    negative = await collect(handle, after_seq=-5)
    assert [f.seq for f in negative] == [f.seq for f in full]


async def test_attach_and_retention() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Hi.")])
    handle = await start_turn(env, conversation)
    assert env.harness.attach(handle.turn_id) is handle
    assert env.harness.attach(uuid.uuid4()) is None
    await collect(handle)
    # finished turns stay attachable ...
    assert env.harness.attach(handle.turn_id) is handle
    # ... until the retention expires
    original = runner_module.FINISHED_TURN_RETENTION_S
    runner_module.FINISHED_TURN_RETENTION_S = -1.0
    try:
        assert env.harness.attach(handle.turn_id) is None
    finally:
        runner_module.FINISHED_TURN_RETENTION_S = original
    assert env.harness.attach(handle.turn_id) is None


async def test_cancel_marks_the_store_and_ends_the_turn() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("A "), 5.0, TextDelta("B")])
    handle = await start_turn(env, conversation)
    await asyncio.sleep(0.05)
    await env.harness.cancel(handle.turn_id)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    assert await env.store.cancel_requested(handle.turn_id)
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "A "
    # cancelling again (or a finished turn) does not raise
    await env.harness.cancel(handle.turn_id)
    assert await env.store.request_cancel(handle.turn_id, user_id=USER_ID) is False


async def test_aclose_during_a_pending_begin_turn_cancels_the_new_turn() -> None:
    store = _SlowBeginStore(creating_content="late turn", pause=0.3)
    env = make_env(store=store)
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("never")])

    async def late_start() -> None:
        with pytest.raises(RuntimeError):
            await env.harness.start_turn(
                conversation=conversation,
                user_id=USER_ID,
                content="late turn",
                client_message_id="late-1",
            )

    task = asyncio.create_task(late_start())
    await asyncio.sleep(0.05)  # the start_turn is now awaiting begin_turn
    await env.harness.aclose()
    await task
    assert env.llm.chat_calls == []  # no model call ever ran
    turns = await env.store.transcript(conversation.id)
    assert len(turns) == 1 and turns[0].status is TurnStatus.CANCELLED


async def test_turn_started_frame_carries_the_message_ids() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("ok")])
    handle = await start_turn(env, conversation, content="Hello there", client_message_id="m-9")
    frames = await collect(handle)
    started = frames[0]
    assert isinstance(started, TurnStarted)
    assert started.conversation_id == conversation.id
    turn = env.store.turns[handle.turn_id]
    assert started.user_message_id == turn.user_message_id
    assert started.assistant_message_id == turn.assistant_message_id
    titled = await env.store.get_conversation(conversation.id, user_id=USER_ID)
    assert titled is not None and titled.title == "Hello there"
    assert all(isinstance(f, TextDeltaFrame) for f in frames[1:-2])
