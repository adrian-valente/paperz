"""The sprint-7 chat contracts' fakes: scripted streaming on ``FakeLlmClient``, the in-memory chat
store, the fake tool registry and the scripted harness (no database, no network)."""

import asyncio
import contextlib
import uuid
from typing import Any

import pytest
from pydantic import BaseModel, Field

from paperz.contracts.chat import (
    TOOL_RESULT_MAX_CHARS,
    ChatScope,
    Evidence,
    ProposalMode,
    StepRecord,
    TextDeltaFrame,
    ToolContext,
    ToolResult,
    ToolSpec,
    ToolSurface,
    TurnDone,
    TurnOutcome,
    TurnStatus,
    chat_event_adapter,
)
from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import (
    FakeChatHarness,
    FakeLlmClient,
    FakeToolRegistry,
    InMemoryChatStore,
    conversation_title,
)
from paperz.contracts.llm import (
    ChatToolCall,
    ChatTurnMessage,
    LlmError,
    LlmUnavailable,
    LlmUsage,
    StreamEnd,
    TextDelta,
    ToolCallRequest,
)


async def _collect(llm: FakeLlmClient) -> list[object]:
    return [
        event
        async for event in llm.stream_chat(
            task=LlmTask.CHAT,
            messages=[ChatTurnMessage(role="user", content="What masking ratio does BERT use?")],
            tools=[],
        )
    ]


async def test_scripted_stream_appends_the_end_with_the_finish_reason() -> None:
    llm = FakeLlmClient()
    call = ChatToolCall(call_id="c1", name="search_library", arguments_json='{"query": "mask"}')
    llm.script_chat([TextDelta("Looking"), ToolCallRequest(call)], [TextDelta("15%.")])
    first = await _collect(llm)
    second = await _collect(llm)
    assert isinstance(first[-1], StreamEnd) and first[-1].finish_reason == "tool_calls"
    assert isinstance(second[-1], StreamEnd) and second[-1].finish_reason == "stop"
    assert len(llm.chat_calls) == 2 and llm.chat_calls[0].task is LlmTask.CHAT
    with pytest.raises(LlmError):
        await _collect(llm)  # nothing scripted any more


async def test_scripted_stream_raises_at_the_scripted_point() -> None:
    llm = FakeLlmClient()
    llm.script_chat([TextDelta("partial"), 0.0, LlmError("boom")])
    seen: list[object] = []
    with pytest.raises(LlmError):
        async for event in llm.stream_chat(task=LlmTask.CHAT, messages=[], tools=[]):
            seen.append(event)
    assert seen == [TextDelta("partial")]


async def test_store_turn_idempotency_title_and_ownership() -> None:
    store = InMemoryChatStore()
    user, other = uuid.uuid4(), uuid.uuid4()
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.LIBRARY, paper_id=None
    )
    assert await store.get_conversation(conversation.id, user_id=other) is None
    first = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user,
        content="  Which of my papers use\nlow-rank RNNs?  ",
        client_message_id="client-1",
    )
    again = await store.begin_turn(
        conversation_id=conversation.id,
        user_id=user,
        content="ignored",
        client_message_id="client-1",
    )
    assert first.created and not again.created and again.turn_id == first.turn_id
    titled = await store.get_conversation(conversation.id, user_id=user)
    assert titled is not None and titled.title == "Which of my papers use low-rank RNNs?"
    await store.record_step(turn_id=first.turn_id, step=StepRecord(step=1, text="x"))
    assert await store.request_cancel(first.turn_id, user_id=other) is False
    assert await store.request_cancel(first.turn_id, user_id=user) is True
    assert await store.cancel_requested(first.turn_id)
    assert await store.transcript(conversation.id) == []  # still running: not in the transcript
    await store.finish_turn(
        turn_id=first.turn_id,
        outcome=TurnOutcome(status=TurnStatus.CANCELLED, content_md="Part", cost_usd=0.01),
    )
    turns = await store.transcript(conversation.id)
    assert [t.assistant_content for t in turns] == ["Part"] and len(turns[0].steps) == 1
    done = await store.get_conversation(conversation.id, user_id=user)
    assert done is not None and done.total_cost_usd == pytest.approx(0.01)
    proposal = await store.create_proposal(
        turn_id=first.turn_id,
        user_id=user,
        paper_id=uuid.uuid4(),
        mode=ProposalMode.APPEND,
        text="Masking ratio: 15%.",
    )
    assert proposal.conversation_id == conversation.id


def test_conversation_title_is_one_truncated_line() -> None:
    title = conversation_title("word " * 40)
    assert len(title) <= 80 and title.endswith("…") and "\n" not in title


class _EchoArgs(BaseModel):
    text: str = Field(description="What to echo.")
    size: int = 1


async def _echo(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
    if args.size > 1:
        await asyncio.sleep(args.size)
    return ToolResult(
        content={"text": args.text * args.size},
        evidence=[Evidence(paper_id=uuid.uuid4(), citation_key="k", kind="paper")],
        summary="echoed",
    )


def _ctx(surface: ToolSurface) -> ToolContext:
    return ToolContext(
        user_id=uuid.uuid4(),
        scope=ChatScope.LIBRARY,
        scope_paper_id=None,
        sessionmaker=None,  # type: ignore[arg-type]  # the echo tool needs no database
        llm=FakeLlmClient(),
        surface=surface,
    )


ECHO: ToolSpec[Any] = ToolSpec(
    name="echo",
    description="Echo the text.",
    args_model=_EchoArgs,
    handler=_echo,
    describe=lambda args: f"Echoed {args.text!r}",
    surfaces=frozenset({ToolSurface.CHAT}),
)


async def test_fake_registry_errors_are_data_and_results_are_bounded() -> None:
    registry = FakeToolRegistry([ECHO], timeout_s=0.5)
    chat = _ctx(ToolSurface.CHAT)
    assert [tool.name for tool in registry.chat_tools(ToolSurface.CHAT)] == ["echo"]
    assert registry.chat_tools(ToolSurface.MCP) == []
    assert registry.describe("echo", '{"text": "hi"}') == "Echoed 'hi'"
    ok = await registry.execute(chat, "echo", '{"text": "hi"}')
    assert ok.error is None and ok.content == {"text": "hi"} and ok.evidence
    invalid = await registry.execute(chat, "echo", '{"size": "x"}')
    assert invalid.error is not None and invalid.error.code == "invalid_arguments"
    hidden = await registry.execute(_ctx(ToolSurface.MCP), "echo", '{"text": "hi"}')
    assert hidden.error is not None and hidden.error.code == "unknown_tool"
    slow = await registry.execute(chat, "echo", '{"text": "x", "size": 2}')
    assert slow.error is not None and slow.error.code == "timeout"
    registry.timeout_s = 5.0
    big_text = "y" * (TOOL_RESULT_MAX_CHARS + 10)
    big = await registry.execute(chat, "echo", '{"text": "' + big_text + '"}')
    assert big.truncated and len(str(big.content)) <= TOOL_RESULT_MAX_CHARS + 40


async def test_fake_harness_streams_reattaches_and_cancels() -> None:
    store = InMemoryChatStore()
    user = uuid.uuid4()
    conversation = await store.create_conversation(
        user_id=user, scope=ChatScope.LIBRARY, paper_id=None
    )
    hold = asyncio.Event()
    harness = FakeChatHarness(store, reply="Fifteen percent of tokens.", hold=hold)
    handle = await harness.start_turn(
        conversation=conversation, user_id=user, content="Ratio?", client_message_id="m-1"
    )
    first_two = []
    async for frame in handle.events():
        first_two.append(frame)
        if len(first_two) == 2:
            break
    assert isinstance(first_two[1], TextDeltaFrame)
    hold.set()
    reattached = [frame async for frame in handle.events(after_seq=2)]
    assert isinstance(reattached[-1], TurnDone)
    assert reattached[-1].status is TurnStatus.COMPLETED
    turns = await store.transcript(conversation.id)
    assert turns[0].assistant_content == "Fifteen percent of tokens."

    held = FakeChatHarness(store, reply="never finished", hold=asyncio.Event())
    running = await held.start_turn(
        conversation=conversation, user_id=user, content="Again?", client_message_id="m-2"
    )
    await asyncio.sleep(0)
    await held.cancel(running.turn_id)
    frames = [frame async for frame in running.events()]
    assert isinstance(frames[-1], TurnDone) and frames[-1].status is TurnStatus.CANCELLED


def test_chat_event_union_discriminates_on_type() -> None:
    turn = uuid.uuid4()
    frame = chat_event_adapter.validate_python(
        {"type": "text.delta", "seq": 3, "turn_id": str(turn), "text": "hi"}
    )
    assert isinstance(frame, TextDeltaFrame) and frame.seq == 3


# --- the on_usage callback of stream_chat -------------------------------------------------


async def test_fake_reports_on_usage_once_on_completion_with_the_end_usage() -> None:
    llm = FakeLlmClient()
    usage = LlmUsage(model=llm.model, input_tokens=10, output_tokens=4, cost_usd=0.01)
    llm.script_chat(
        [TextDelta("hi"), StreamEnd(finish_reason="stop", usage=usage, usage_estimated=True)]
    )
    seen: list[tuple[LlmUsage, bool]] = []
    async for _event in llm.stream_chat(
        task=LlmTask.CHAT,
        messages=[ChatTurnMessage(role="user", content="q")],
        tools=[],
        on_usage=lambda u, est: seen.append((u, est)),
    ):
        pass
    assert seen == [(usage, True)]


async def test_fake_reports_a_deterministic_partial_usage_once_on_early_close() -> None:
    llm = FakeLlmClient(cost_per_call=0.005)
    llm.script_chat([TextDelta("partial "), 5.0, TextDelta("more")])
    seen: list[tuple[LlmUsage, bool]] = []
    stream: Any = llm.stream_chat(
        task=LlmTask.CHAT,
        messages=[ChatTurnMessage(role="user", content="12345678")],
        tools=[],
        on_usage=lambda u, est: seen.append((u, est)),
    )
    first = await stream.__anext__()
    assert isinstance(first, TextDelta) and first.text == "partial "
    await stream.aclose()  # the consumer stops early
    assert len(seen) == 1
    usage, estimated = seen[0]
    assert estimated is True
    assert usage.input_tokens == 2  # 8 request chars // 4
    assert usage.output_tokens == 2  # the 8 chars of "partial " yielded so far // 4
    assert usage.cost_usd == 0.005  # a call bills as a whole
    assert usage.model == llm.model


async def test_fake_reports_partial_usage_once_on_a_scripted_mid_stream_error() -> None:
    llm = FakeLlmClient()
    llm.script_chat([TextDelta("partial "), LlmError("boom")])
    seen: list[tuple[LlmUsage, bool]] = []
    with pytest.raises(LlmError):
        async for _event in llm.stream_chat(
            task=LlmTask.CHAT,
            messages=[ChatTurnMessage(role="user", content="12345678")],
            tools=[],
            on_usage=lambda u, est: seen.append((u, est)),
        ):
            pass
    assert len(seen) == 1 and seen[0][1] is True and seen[0][0].output_tokens == 2


async def test_fake_does_not_report_usage_when_no_event_was_yielded() -> None:
    llm = FakeLlmClient()
    llm.unavailable = 1
    seen: list[tuple[LlmUsage, bool]] = []
    with pytest.raises(LlmUnavailable):
        async for _event in llm.stream_chat(
            task=LlmTask.CHAT,
            messages=[ChatTurnMessage(role="user", content="q")],
            tools=[],
            on_usage=lambda u, est: seen.append((u, est)),
        ):
            pass
    assert seen == []


async def test_fake_reports_on_usage_before_yielding_stream_end() -> None:
    # like the real client: a Stop in the same tick as StreamEnd must still report the
    # scripted usage, not an estimated partial
    llm = FakeLlmClient()
    usage = LlmUsage(model=llm.model, input_tokens=10, output_tokens=4, cost_usd=0.01)
    llm.script_chat([TextDelta("hi"), StreamEnd(finish_reason="stop", usage=usage)])
    order: list[str] = []
    async for _event in llm.stream_chat(
        task=LlmTask.CHAT,
        messages=[ChatTurnMessage(role="user", content="q")],
        tools=[],
        on_usage=lambda u, est: order.append("usage"),
    ):
        order.append("event")
    assert order == ["event", "usage", "event"]  # the usage report precedes the StreamEnd event


async def test_fake_reports_partial_usage_when_a_started_step_is_closed_before_any_event() -> None:
    # the real client records the input tokens once a response arrived, even if no chunk was
    # yielded yet: a started scripted step reports a partial on close/failure
    llm = FakeLlmClient()
    llm.script_chat([5.0])  # the step starts (script popped) but yields nothing yet
    seen: list[tuple[LlmUsage, bool]] = []
    stream: Any = llm.stream_chat(
        task=LlmTask.CHAT,
        messages=[ChatTurnMessage(role="user", content="12345678")],
        tools=[],
        on_usage=lambda u, est: seen.append((u, est)),
    )
    pending = asyncio.create_task(stream.__anext__())
    await asyncio.sleep(0.05)  # the step has started
    pending.cancel()
    with contextlib.suppress(BaseException):
        await pending
    await stream.aclose()
    assert len(seen) == 1
    usage, estimated = seen[0]
    assert estimated is True
    assert usage.input_tokens == 2  # 8 request chars // 4
    assert usage.output_tokens == 1  # max(1, 0 // 4): nothing produced yet
    assert usage.cost_usd == llm.cost_per_call
