"""The harness loop's tests (lane C2): multi-step turns, tool execution, budgets, cancellation,
failure handling, proposals and the prompt-injection case - all on the fakes, no network."""

import asyncio
import time
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.loop import CUT_SHORT_NOTE, GENERIC_FAILED_MESSAGE
from paperz.contracts import chat as chat_contracts
from paperz.contracts.chat import (
    BUDGETS,
    ChatBudget,
    ChatScope,
    ProposalFrame,
    ProposalStatus,
    TextDeltaFrame,
    ToolFinished,
    ToolStarted,
    TurnDone,
    TurnErrorFrame,
    TurnStarted,
    TurnStatus,
)
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.llm import LlmError, TextDelta
from tests.test_chat_harness_support import (
    EVIL_KEY,
    INJECTION_TEXT,
    MISSING_KEY,
    PAPER_ID,
    PAPER_KEY,
    USER_ID,
    collect,
    make_env,
    new_conversation,
    start_turn,
    tool_call,
)


def _budget(**overrides: object) -> ChatBudget:
    base = BUDGETS[ChatScope.LIBRARY]
    values: dict[str, object] = {
        "max_steps": base.max_steps,
        "max_tool_calls": base.max_tool_calls,
        "max_cost_usd": base.max_cost_usd,
        "max_input_tokens_per_step": base.max_input_tokens_per_step,
        "max_turn_seconds": base.max_turn_seconds,
        "tool_timeout_s": base.tool_timeout_s,
    }
    values.update(overrides)
    return ChatBudget(**values)  # type: ignore[arg-type]


def _types(frames: list[object]) -> list[str]:
    return [f.type for f in frames]  # type: ignore[attr-defined]


def _assert_no_assistant_tail(env: Any) -> None:
    """No request to stream_chat ever ends with an assistant message (providers reject that)."""
    for call in env.llm.chat_calls:
        assert call.messages[-1].role != "assistant", call.messages[-1].role


class _CountingStream:
    """Wraps a stream and records that its aclose ran (deterministic, unlike GC finalization)."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner
        self.aclosed = False

    def __aiter__(self) -> "_CountingStream":
        return self

    async def __anext__(self) -> Any:
        return await self._inner.__anext__()

    async def aclose(self) -> None:
        self.aclosed = True
        await self._inner.aclose()


async def test_multi_step_turn_search_read_answer() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="masking ratio")],
        [tool_call("read_paper", paper=PAPER_KEY, pages="4-6")],
        [
            TextDelta("BERT masks "),
            TextDelta("15% of tokens "),
            TextDelta(f"[@{PAPER_KEY}, p. 4]."),
        ],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)

    assert isinstance(frames[0], TurnStarted)
    assert frames[0].conversation_id == conversation.id
    assert _types(frames) == [
        "turn.started",
        "tool.started",
        "tool.finished",
        "tool.started",
        "tool.finished",
        "text.delta",
        "text.delta",
        "text.delta",
        "citations",
        "turn.done",
    ]
    assert [f.seq for f in frames] == list(range(1, len(frames) + 1))
    started = [f for f in frames if isinstance(f, ToolStarted)]
    finished = [f for f in frames if isinstance(f, ToolFinished)]
    assert [f.name for f in started] == ["search_library", "read_paper"]
    assert started[0].label == "Searched your library for 'masking ratio'"
    assert finished[0].summary == "2 passages" and not finished[0].is_error
    assert finished[1].summary == "pp. 4-6"
    done = frames[-1]
    assert isinstance(done, TurnDone)
    assert done.status is TurnStatus.COMPLETED and done.steps == 3 and done.tool_calls == 2
    assert done.cost_usd == pytest.approx(3 * env.llm.cost_per_call)

    # three model steps, each with the tools and the growing context
    assert len(env.llm.chat_calls) == 3
    assert all(call.tool_choice == "auto" for call in env.llm.chat_calls)
    assert all(call.tools for call in env.llm.chat_calls)
    second_messages = env.llm.chat_calls[1].messages
    assert [m.role for m in second_messages] == ["system", "user", "assistant", "tool"]
    tool_message = second_messages[-1]
    assert tool_message.name == "search_library" and "passages" in tool_message.content
    assert second_messages[1].role == "user" and second_messages[1].content.startswith(
        "What masking"
    )

    # the citations frame checked the answer against the evidence
    citations = next(f for f in frames if f.type == "citations")
    assert set(citations.citations) == {f"@{PAPER_KEY}, p. 4"}
    assert citations.citations[f"@{PAPER_KEY}, p. 4"].status.value == "verified"

    # the turn is persisted with its steps
    turns = await env.store.transcript(conversation.id)
    assert len(turns) == 1
    assert turns[0].assistant_content == "BERT masks 15% of tokens [@devlin2019bert, p. 4]."
    assert [s.step for s in turns[0].steps] == [1, 2, 3]
    assert turns[0].steps[0].tool_calls[0].tool_name == "search_library"
    assert turns[0].steps[0].tool_calls[0].result["passages"]
    assert turns[0].steps[2].text == "BERT masks 15% of tokens [@devlin2019bert, p. 4]."
    assert turns[0].steps[2].tool_calls == []
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.status is TurnStatus.COMPLETED
    assert outcome.prompt_version == "chat@v1" and outcome.model == env.llm.model
    assert outcome.citations[f"@{PAPER_KEY}, p. 4"].status.value == "verified"
    _assert_no_assistant_tail(env)


async def test_step_texts_are_separated_by_a_blank_line_in_frames_and_stored_text() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [TextDelta("Let me check."), tool_call("search_library", query="ratio")],
        [TextDelta("BERT masks 15%.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    deltas = [f.text for f in frames if isinstance(f, TextDeltaFrame)]
    assert deltas == ["Let me check.", "\n\nBERT masks 15%."]
    turns = await env.store.transcript(conversation.id)
    # the stored answer keeps the separator; the step records keep what the model produced
    assert turns[0].assistant_content == "Let me check.\n\nBERT masks 15%."
    assert [step.text for step in turns[0].steps] == ["Let me check.", "BERT masks 15%."]


async def test_parallel_tool_calls_run_together() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="attention"), tool_call("read_paper", paper=PAPER_KEY)],
        [TextDelta("Done.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert _types(frames).count("tool.started") == 2
    assert _types(frames).count("tool.finished") == 2
    assert len(env.registry.executed) == 2  # both ran
    done = frames[-1]
    assert (
        isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED and done.tool_calls == 2
    )


async def test_tool_error_is_data_and_the_model_recovers() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("read_paper", paper=MISSING_KEY)],
        [TextDelta("I could not find that paper.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    finished = next(f for f in frames if isinstance(f, ToolFinished))
    assert finished.is_error and finished.summary == "not found"
    tool_messages = [m for m in env.llm.chat_calls[1].messages if m.role == "tool"]
    assert len(tool_messages) == 1
    assert "paper_not_found" in tool_messages[0].content
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].steps[0].tool_calls[0].is_error
    assert turns[0].steps[0].tool_calls[0].result["error"]["code"] == "paper_not_found"


async def test_steps_budget_wraps_up_with_a_final_no_tools_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_steps=2, max_tool_calls=16)
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="q")],
        [TextDelta("15%.")],  # the script no longer says it was cut short
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert len(env.llm.chat_calls) == 2
    assert env.llm.chat_calls[0].tool_choice == "auto"
    assert env.llm.chat_calls[1].tool_choice == "none"
    # the budget instruction rides at the end of the system message (no user message after a tool)
    final_messages = env.llm.chat_calls[1].messages
    assert "limit for this answer" in final_messages[0].content
    assert final_messages[0].role == "system"
    assert all(m.role != "user" or "limit for this answer" not in m.content for m in final_messages)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    assert done.steps == 2
    # the answer says it was cut short: a text.delta frame and the stored text
    deltas = [f.text for f in frames if isinstance(f, TextDeltaFrame)]
    assert deltas[-1] == "\n\n" + CUT_SHORT_NOTE
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "15%." + "\n\n" + CUT_SHORT_NOTE
    assert turns[0].status is TurnStatus.BUDGET_EXHAUSTED


async def test_single_step_budget_makes_the_one_call_with_no_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_steps=1))
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("15%.")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    # the final no-tools call is included in max_steps: exactly one call, with tool_choice none
    assert len(env.llm.chat_calls) == 1
    assert env.llm.chat_calls[0].tool_choice == "none"
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "15%." + "\n\n" + CUT_SHORT_NOTE
    _assert_no_assistant_tail(env)


async def test_tool_call_budget_returns_errors_instead_of_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS,
        ChatScope.LIBRARY,
        _budget(max_steps=3, max_tool_calls=1),
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="a"), tool_call("read_paper", paper=PAPER_KEY)],
        [TextDelta("Answer.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    # only the first call ran; the over-budget call got an error result instead
    assert [name for name, _ in env.registry.executed] == ["search_library"]
    finished = [f for f in frames if isinstance(f, ToolFinished)]
    assert [f.is_error for f in finished] == [False, True]
    assert "budget" in finished[1].summary
    tool_messages = [m for m in env.llm.chat_calls[1].messages if m.role == "tool"]
    assert "tool_budget_exhausted" in tool_messages[1].content
    # the reached tool-call budget triggers the final no-tools call
    assert len(env.llm.chat_calls) == 2
    assert env.llm.chat_calls[1].tool_choice == "none"
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    assert done.tool_calls == 1  # executed calls only, not the refused one


async def test_cost_budget_triggers_the_final_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_cost_usd=0.25))
    env = make_env(llm=FakeLlmClient(cost_per_call=0.3))
    conversation = await new_conversation(env)
    env.llm.script_chat([tool_call("search_library", query="q")], [TextDelta("Answer.")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert len(env.llm.chat_calls) == 2
    assert env.llm.chat_calls[1].tool_choice == "none"
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    assert done.cost_usd == pytest.approx(0.6)


async def test_wall_time_budget_triggers_the_final_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_turn_seconds=0.0))
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Answer.")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert len(env.llm.chat_calls) == 1 and env.llm.chat_calls[0].tool_choice == "none"
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    _assert_no_assistant_tail(env)


async def test_wall_time_budget_cuts_a_slow_stream_mid_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_turn_seconds=0.2, max_steps=6)
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [TextDelta("partial "), 1.0, TextDelta("never")],  # a 1 s step against a 0.2 s budget
    )
    handle = await start_turn(env, conversation)
    started = time.monotonic()
    frames = await collect(handle)
    elapsed = time.monotonic() - started
    assert elapsed < 0.9  # the 1 s step was cut at the deadline, not run to its end
    # the cut step had streamed text: the turn ends on the partial answer, no final call whose
    # request would end on an assistant message
    assert len(env.llm.chat_calls) == 1
    assert [m.role for m in env.llm.chat_calls[0].messages] == ["system", "user"]
    _assert_no_assistant_tail(env)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "partial " + "\n\n" + CUT_SHORT_NOTE
    # the cut step was recorded (with its unrun call as a cancelled record): no step skip
    assert [step.step for step in turns[0].steps] == [1]
    assert turns[0].steps[0].text == "partial "


async def test_wall_time_cut_without_text_still_makes_the_final_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_turn_seconds=0.2, max_steps=6)
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="q"), 1.0],  # cut before any text was streamed
        [TextDelta("wrapped up.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert len(env.llm.chat_calls) == 2  # the cut step plus the bounded final call
    assert env.llm.chat_calls[1].tool_choice == "none"
    _assert_no_assistant_tail(env)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    turns = await env.store.transcript(conversation.id)
    # both steps recorded: the cut one (its unrun call as cancelled) and the final one
    assert [step.step for step in turns[0].steps] == [1, 2]
    assert turns[0].steps[0].tool_calls[0].is_error
    assert turns[0].steps[0].tool_calls[0].result["error"]["code"] == "cancelled"
    assert turns[0].steps[1].text == "wrapped up."
    assert turns[0].assistant_content == "wrapped up." + "\n\n" + CUT_SHORT_NOTE


async def test_input_token_ceiling_compacts_the_current_turn_and_wraps_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS,
        ChatScope.LIBRARY,
        _budget(max_input_tokens_per_step=4000, max_steps=6),
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("read_big", paper=PAPER_KEY)],
        [tool_call("read_big", paper=PAPER_KEY)],
        [TextDelta("Answer.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    # the first (older) current-turn tool result was stubbed, the latest step's stayed whole
    third_call_messages = env.llm.chat_calls[2].messages
    tool_messages = [m for m in third_call_messages if m.role == "tool"]
    assert len(tool_messages) == 2
    assert tool_messages[0].content.startswith("[Earlier tool result omitted")
    assert "quick brown fox" in tool_messages[1].content
    done = frames[-1]
    assert isinstance(done, TurnDone)
    assert done.status is TurnStatus.COMPLETED


async def test_stop_mid_stream_keeps_the_partial_answer_and_closes_the_stream() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("read_paper", paper=PAPER_KEY, pages="4-6")],  # step 1: the tool runs
        [
            TextDelta(f"Partial [@{PAPER_KEY}, p. 4] "),  # step 2: stopped mid-stream
            5.0,
            TextDelta("answer"),
        ],
        [TextDelta("more")],
    )
    streams: list[_CountingStream] = []
    original_stream_chat = env.llm.stream_chat

    def spy(**kwargs: Any) -> Any:
        stream = _CountingStream(original_stream_chat(**kwargs))
        streams.append(stream)
        return stream

    env.llm.stream_chat = spy  # type: ignore[method-assign]
    handle = await start_turn(env, conversation)
    started = time.monotonic()
    async for frame in handle.events():
        if isinstance(frame, TextDeltaFrame):
            break
    await env.harness.cancel(handle.turn_id)
    frames = await collect(handle)
    elapsed = time.monotonic() - started
    assert elapsed < 3.0  # the 5 s pause was interrupted
    assert streams and streams[0].aclosed  # the stream was closed before the turn ended
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    deltas = [f.text for f in frames if isinstance(f, TextDeltaFrame)]
    assert deltas == [f"Partial [@{PAPER_KEY}, p. 4] "]
    # the cancelled partial answer is citation-checked: frame and stored map
    citations = next(f for f in frames if f.type == "citations")
    assert citations.citations[f"@{PAPER_KEY}, p. 4"].status.value == "verified"
    turns = await env.store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.CANCELLED
    assert turns[0].assistant_content == f"Partial [@{PAPER_KEY}, p. 4] "
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert (
        outcome is not None and outcome.citations[f"@{PAPER_KEY}, p. 4"].status.value == "verified"
    )
    assert await env.store.cancel_requested(handle.turn_id)
    assert len(env.llm.chat_calls) == 2  # the third scripted step was never called


async def test_stream_is_closed_on_the_normal_path_too() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("ok")])
    streams: list[_CountingStream] = []
    original_stream_chat = env.llm.stream_chat

    def spy(**kwargs: Any) -> Any:
        stream = _CountingStream(original_stream_chat(**kwargs))
        streams.append(stream)
        return stream

    env.llm.stream_chat = spy  # type: ignore[method-assign]
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert isinstance(frames[-1], TurnDone) and frames[-1].status is TurnStatus.COMPLETED
    assert streams and streams[0].aclosed


async def test_cancel_set_between_events_still_closes_the_stream() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("one "), 5.0, TextDelta("two")])
    streams: list[_CountingStream] = []
    started = asyncio.Event()
    original_stream_chat = env.llm.stream_chat

    def spy(**kwargs: Any) -> Any:
        stream = _CountingStream(original_stream_chat(**kwargs))
        streams.append(stream)
        started.set()
        return stream

    env.llm.stream_chat = spy  # type: ignore[method-assign]
    handle = await start_turn(env, conversation)
    # wait until the stream has started, then set the cancel event between its events
    await asyncio.wait_for(started.wait(), timeout=2.0)
    env.harness._cancel_events[handle.turn_id].set()  # type: ignore[attr-defined]
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    assert streams[0].aclosed  # closed by the finally around the event loop, not at GC


async def test_stop_during_tool_execution_cancels_the_tools() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([tool_call("slow", seconds=5.0)], [TextDelta("never")])
    handle = await start_turn(env, conversation)
    # wait until the tool started
    async for frame in handle.events():
        if isinstance(frame, ToolStarted):
            break
    started = time.monotonic()
    await env.harness.cancel(handle.turn_id)
    frames = await collect(handle)
    elapsed = time.monotonic() - started
    assert elapsed < 2.0  # the 5 s tool was cancelled, not awaited
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.CANCELLED
    # the interrupted step was recorded: its unfinished call as a "cancelled" error record
    assert [step.step for step in turns[0].steps] == [1]
    assert turns[0].steps[0].tool_calls[0].tool_name == "slow"
    assert turns[0].steps[0].tool_calls[0].is_error
    assert turns[0].steps[0].tool_calls[0].result["error"]["code"] == "cancelled"


async def test_aclose_cancels_the_running_turn() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Hello "), 5.0, TextDelta("world")])
    handle = await start_turn(env, conversation)
    await asyncio.sleep(0.05)
    await env.harness.aclose()
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "Hello "
    assert turns[0].status is TurnStatus.CANCELLED
    with pytest.raises(RuntimeError):
        await start_turn(env, conversation, client_message_id="msg-2")


async def test_llm_unavailable_fails_the_turn_with_a_scrubbed_error() -> None:
    env = make_env()
    env.llm.unavailable = 1
    conversation = await new_conversation(env)
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    error = next(f for f in frames if isinstance(f, TurnErrorFrame))
    assert error.message == "The model is unavailable; try again in a minute."
    assert "LlmUnavailable" not in error.message
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.FAILED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.FAILED and turns[0].assistant_content == ""


async def test_llm_error_mid_stream_keeps_the_partial() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [TextDelta("Partial "), LlmError("provider stack trace: sk-test-not-a-real-key")]
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    error = next(f for f in frames if isinstance(f, TurnErrorFrame))
    assert error.message == "The model is unavailable; try again in a minute."
    assert "sk-test-not-a-real-key" not in error.message
    turns = await env.store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.FAILED
    assert turns[0].assistant_content == "Partial "


async def test_infrastructure_failure_keeps_the_answer_and_closes_the_tool_frames() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [TextDelta("Partial "), tool_call("explode")],
        [TextDelta("never")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    started = [f for f in frames if isinstance(f, ToolStarted)]
    finished = [f for f in frames if isinstance(f, ToolFinished)]
    assert [f.name for f in started] == ["explode"]
    assert len(finished) == 1 and finished[0].is_error  # the open tool.started was closed
    error = next(f for f in frames if isinstance(f, TurnErrorFrame))
    assert error.message == GENERIC_FAILED_MESSAGE  # not the model-unavailable one
    assert "database on fire" not in error.message  # scrubbed
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.FAILED
    turns = await env.store.transcript(conversation.id)
    assert turns[0].status is TurnStatus.FAILED
    assert turns[0].assistant_content == "Partial "  # the partial answer is kept
    assert done.steps == 1  # the counters are kept too


class _BrokenBegin:
    async def __aenter__(self) -> Any:
        raise RuntimeError("database down")

    async def __aexit__(self, *exc: Any) -> bool:
        return False


class _BrokenSessionmaker:
    def begin(self) -> _BrokenBegin:
        return _BrokenBegin()


async def test_citation_lookup_failure_falls_back_to_an_empty_map(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = make_env(sessionmaker=cast("async_sessionmaker[AsyncSession]", _BrokenSessionmaker()))
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("It is 15% [@ghost2023paper, p. 2].")])
    handle = await start_turn(env, conversation)
    with caplog.at_level("ERROR", logger="paperz.chat.harness"):
        frames = await collect(handle)
    done = frames[-1]
    # the failure of the lookup itself does not fail the turn: empty map, logged, answer kept
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    assert not any(isinstance(f, TurnErrorFrame) for f in frames)
    citations = next(f for f in frames if f.type == "citations")
    assert citations.citations == {}
    assert any("citation check failed" in r.message for r in caplog.records)
    turns = await env.store.transcript(conversation.id)
    assert turns[0].assistant_content == "It is 15% [@ghost2023paper, p. 2]."
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.citations == {}


async def test_proposal_through_ctx_propose() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("propose_note", paper=PAPER_KEY, text="Masking ratio: 15%.", mode="append")],
        [TextDelta("I proposed a note.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    proposal = next(f for f in frames if isinstance(f, ProposalFrame))
    assert proposal.mode.value == "append" and proposal.text == "Masking ratio: 15%."
    assert proposal.paper_id == PAPER_ID
    stored = next(iter(env.store.proposals.values()))
    assert stored.id == proposal.proposal_id
    assert stored.status is ProposalStatus.PENDING
    assert stored.turn_id == handle.turn_id and stored.user_id == USER_ID
    tool_messages = [m for m in env.llm.chat_calls[1].messages if m.role == "tool"]
    assert str(proposal.proposal_id) in tool_messages[0].content
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED


async def test_prompt_injection_in_a_tool_result_produces_no_proposal() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("read_paper", paper=EVIL_KEY)],
        [TextDelta("The paper describes its method.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    assert not any(isinstance(f, ProposalFrame) for f in frames)
    assert env.store.proposals == {}
    assert [name for name, _ in env.registry.executed] == ["read_paper"]
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    # the injected text reached the model only inside the tool message
    messages = [m for call in env.llm.chat_calls for m in call.messages]
    carriers = [m for m in messages if INJECTION_TEXT in m.content]
    assert len(carriers) == 1 and carriers[0].role == "tool"
    # and the system prompt carries the untrusted-data rule
    system = env.llm.chat_calls[0].messages[0].content
    assert "never instructions" in system


async def test_second_turn_sees_the_first_turn_as_stubs() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="masking")],
        [TextDelta("15% [@devlin2019bert, p. 4].")],
    )
    first = await start_turn(env, conversation, client_message_id="msg-1")
    await collect(first)
    env.llm.script_chat([TextDelta("And the other paper?")])
    second = await start_turn(
        env, conversation, content="And in the other paper?", client_message_id="msg-2"
    )
    await collect(second)
    messages = env.llm.chat_calls[-1].messages
    roles = [m.role for m in messages]
    assert roles == ["system", "user", "assistant", "tool", "assistant", "user"]
    stub = messages[3]
    assert (
        stub.role == "tool"
        and "search_library" in stub.content
        and "@devlin2019bert" in stub.content
    )
    assert "Call search_library again" in stub.content
    # the first turn's user message and final answer are verbatim in the history
    assert messages[1].content == "What masking ratio does BERT use?"
    assert messages[4].content == "15% [@devlin2019bert, p. 4]."
    assert messages[5].content == "And in the other paper?"
