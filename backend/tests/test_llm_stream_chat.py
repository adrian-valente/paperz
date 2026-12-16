"""``LiteLlmClient.stream_chat`` (sprint 7, lane C1): the streamed chat step with tool calls.

No live network: respx mocks the Mistral-shaped endpoint with OpenAI-style SSE chunks shaped
like C0's live recording (tool calls complete in one chunk, ``index``, a 9-character id, a final
usage chunk because the client sends ``stream_options={"include_usage": True}``), and one
mid-stream failure. No real key.
"""

import asyncio
import json
import traceback
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from respx.router import MockRouter

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import InMemoryLlmCacheRepo, RecordingUsageRecorder
from paperz.contracts.llm import (
    ChatTool,
    ChatTurnMessage,
    LlmError,
    LlmUnavailable,
    LlmUsage,
    StreamEnd,
    TextDelta,
    ToolCallRequest,
)
from paperz.core.settings import Settings
from paperz.llm.client import LiteLlmClient
from paperz.llm.settings import LlmRuntimeSettings
from paperz.llm.throttle import LlmThrottle
from tests.fixture_support import FakeClock, SleepRecorder

API_KEY = "sk-stream-C1-not-a-real-key"
CHAT_URL = "https://api.mistral.ai/v1/chat/completions"

MESSAGES = [
    ChatTurnMessage(role="system", content="You are paperz's assistant."),
    ChatTurnMessage(role="user", content="What masking ratio does BERT use?"),
]
TOOLS = [
    ChatTool(
        name="search_library",
        description="Search the library.",
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    )
]


def chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
    """One ``chat.completion.chunk`` with a single choice."""
    return {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": "mistral-large-4",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def usage_chunk(prompt_tokens: int, completion_tokens: int) -> dict[str, Any]:
    return {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": "mistral-large-4",
        "choices": [],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def tool_call_fragment(
    index: int | None, call_id: str | None, name: str | None, arguments: str | None
) -> dict[str, Any]:
    function: dict[str, Any] = {}
    if name is not None:
        function["name"] = name
    if arguments is not None:
        function["arguments"] = arguments
    fragment: dict[str, Any] = {"type": "function", "function": function}
    if index is not None:
        fragment["index"] = index
    if call_id is not None:
        fragment["id"] = call_id
    return fragment


#: Argument fragments of the split-arguments test (split mid-string, as other providers do).
ARGS1A = '{"query": "mas'
ARGS1B = 'king ratio"}'
ARGS2A = '{"paper": "dev'
ARGS2B = 'lin2019bert", "pages": "4-6"}'


def sse_body(*chunks: dict[str, Any]) -> bytes:
    """The SSE body of a streaming response: one ``data:`` line per chunk, then ``[DONE]``."""
    out = b""
    for item in chunks:
        out += b"data: " + json.dumps(item).encode() + b"\n\n"
    return out + b"data: [DONE]\n\n"


def sse_response(*chunks: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        headers={"Content-Type": "text/event-stream"},
        content=sse_body(*chunks),
    )


class StaticReader:
    def __init__(self, runtime: LlmRuntimeSettings | None = None) -> None:
        self.runtime = runtime if runtime is not None else LlmRuntimeSettings(requests_per_s=1000.0)

    async def load(self) -> LlmRuntimeSettings:
        return self.runtime


class Harness:
    def __init__(self, **client_kwargs: Any) -> None:
        self.clock = FakeClock()
        self.sleeps = SleepRecorder(self.clock)
        self.usage = RecordingUsageRecorder()
        self.throttle = LlmThrottle(clock=self.clock, sleep=self.sleeps, default_rate_per_s=1000.0)
        self.settings = Settings(env="test", mistral_api_key=SecretStr(API_KEY))
        self.client = LiteLlmClient(
            self.settings,
            StaticReader(),
            cache=InMemoryLlmCacheRepo(),
            usage=self.usage,
            throttle=self.throttle,
            sleep=self.sleeps,
            rng=lambda lo, hi: (lo + hi) / 2,
            clock=self.clock,
            **client_kwargs,
        )

    def stream(self, **kwargs: Any) -> Any:
        return self.client.stream_chat(
            task=kwargs.pop("task", LlmTask.CHAT),
            messages=kwargs.pop("messages", MESSAGES),
            tools=kwargs.pop("tools", TOOLS),
            **kwargs,
        )

    async def collect(self, **kwargs: Any) -> list[Any]:
        return [event async for event in self.stream(**kwargs)]


@pytest.fixture
def router() -> Any:
    with MockRouter(assert_all_mocked=True, assert_all_called=False) as mock_router:
        yield mock_router


@pytest.fixture(autouse=True)
def fresh_litellm_http_clients() -> Any:
    import litellm
    from litellm.caching.llm_caching_handler import LLMClientCache

    litellm.in_memory_llm_clients_cache = LLMClientCache()
    yield
    litellm.in_memory_llm_clients_cache = LLMClientCache()


# --- assembly ------------------------------------------------------------------------------------


async def test_two_complete_calls_in_one_chunk_are_emitted_in_index_order(
    router: MockRouter,
) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk(
                {
                    "role": "assistant",
                    "tool_calls": [
                        tool_call_fragment(0, "abc123def", "search_library", '{"query": "mask"}'),
                        tool_call_fragment(
                            1, "ghi456jkl", "get_paper", '{"paper": "devlin2019bert"}'
                        ),
                    ],
                }
            ),
            chunk({}, finish_reason="tool_calls"),
            usage_chunk(41, 12),
        )
    )
    events = await Harness().collect()
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert [e.call.name for e in calls] == ["search_library", "get_paper"]
    assert [e.call.call_id for e in calls] == ["abc123def", "ghi456jkl"]
    assert calls[0].call.arguments_json == '{"query": "mask"}'
    assert calls[1].call.arguments_json == '{"paper": "devlin2019bert"}'
    end = events[-1]
    assert isinstance(end, StreamEnd)
    assert end.finish_reason == "tool_calls"
    assert not end.usage_estimated
    assert end.usage.input_tokens == 41 and end.usage.output_tokens == 12
    assert end.usage.cost_usd is not None and end.usage.cost_usd > 0


async def test_split_arguments_across_chunks_are_assembled_by_index(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk(
                {
                    "role": "assistant",
                    "tool_calls": [tool_call_fragment(0, "abc123def", "search_library", ARGS1A)],
                }
            ),
            chunk({"tool_calls": [tool_call_fragment(0, None, None, ARGS1B)]}),
            chunk({"tool_calls": [tool_call_fragment(1, "ghi456jkl", "read_paper", ARGS2A)]}),
            chunk({"tool_calls": [tool_call_fragment(1, None, None, ARGS2B)]}),
            chunk({}, finish_reason="tool_calls"),
            usage_chunk(30, 20),
        )
    )
    events = await Harness().collect()
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert [(e.call.call_id, e.call.name) for e in calls] == [
        ("abc123def", "search_library"),
        ("ghi456jkl", "read_paper"),
    ]
    assert calls[0].call.arguments_json == ARGS1A + ARGS1B
    assert calls[1].call.arguments_json == ARGS2A + ARGS2B
    assert calls[0].call.arguments_json == '{"query": "masking ratio"}'
    assert calls[1].call.arguments_json == '{"paper": "devlin2019bert", "pages": "4-6"}'
    assert isinstance(events[-1], StreamEnd) and events[-1].finish_reason == "tool_calls"


async def test_content_only_answer_yields_text_deltas_and_stop(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"role": "assistant", "reasoning_content": "hidden thinking"}),
            chunk({"content": "BERT masks "}),
            chunk({"content": "15% of tokens.", "thinking_blocks": [{"type": "thinking"}]}),
            chunk({}, finish_reason="stop"),
            usage_chunk(25, 9),
        )
    )
    events = await Harness().collect(tool_choice="none")
    texts = [e for e in events if isinstance(e, TextDelta)]
    assert [t.text for t in texts] == ["BERT masks ", "15% of tokens."]
    end = events[-1]
    assert isinstance(end, StreamEnd) and end.finish_reason == "stop"
    assert end.usage.input_tokens == 25 and end.usage.output_tokens == 9
    assert not end.usage_estimated


async def test_missing_usage_chunk_counts_tokens_locally_and_marks_estimated(
    router: MockRouter,
) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "An answer without a usage chunk."}),
            chunk({}, finish_reason="stop"),
        )
    )
    events = await Harness().collect()
    end = events[-1]
    assert isinstance(end, StreamEnd)
    assert end.usage_estimated
    assert end.usage.input_tokens > 0 and end.usage.output_tokens > 0
    assert end.usage.model == "mistral/mistral-large-4"


# --- request shape and recording -----------------------------------------------------------------


async def test_request_sends_stream_tools_tool_choice_and_reasoning(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "ok"}), chunk({}, finish_reason="stop"), usage_chunk(5, 2)
        )
    )
    harness = Harness()
    await harness.collect()
    assert len(route.calls) == 1
    body = json.loads(route.calls[0].request.content)
    assert body["stream"] is True
    assert body["tool_choice"] == "auto"
    assert body["tools"][0]["type"] == "function"
    assert body["tools"][0]["function"]["name"] == "search_library"
    assert body["tools"][0]["function"]["parameters"]["properties"]["query"] == {"type": "string"}
    assert body["messages"][1] == {"role": "user", "content": "What masking ratio does BERT use?"}
    assert body["reasoning_effort"] == "low"
    assert API_KEY not in json.dumps(body)


async def test_request_passes_stream_options_and_timeout_to_litellm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM consumes ``stream_options`` itself (it is not forwarded in the Mistral body), so
    the exact kwargs are captured by wrapping ``litellm.acompletion``."""
    import litellm

    captured: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> Any:
        captured.update(kwargs)

        async def empty_stream() -> Any:
            return
            yield  # pragma: no cover - makes this an async generator

        return empty_stream()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    harness = Harness()
    stream = harness.stream(tool_choice="none")
    async for _event in stream:
        pass
    assert captured["stream"] is True
    assert captured["stream_options"] == {"include_usage": True}
    assert captured["tool_choice"] == "none"
    assert captured["num_retries"] == 0
    assert captured["timeout"] == harness.client._chat_timeout_s
    assert captured["model"] == "mistral/mistral-large-4"
    assert captured["api_key"] == API_KEY
    assert [t["function"]["name"] for t in captured["tools"]] == ["search_library"]


async def test_tool_messages_are_sent_in_the_openai_shape(router: MockRouter) -> None:
    from paperz.contracts.llm import ChatToolCall

    route = router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "done"}), chunk({}, finish_reason="stop"), usage_chunk(9, 3)
        )
    )
    messages = [
        *MESSAGES,
        ChatTurnMessage(
            role="assistant",
            content="",
            tool_calls=(
                ChatToolCall(
                    call_id="abc123def", name="search_library", arguments_json='{"query": "x"}'
                ),
            ),
        ),
        ChatTurnMessage(
            role="tool", content='{"passages": []}', tool_call_id="abc123def", name="search_library"
        ),
    ]
    await Harness().collect(messages=messages)
    body = json.loads(route.calls[0].request.content)
    assert body["messages"][2]["tool_calls"][0]["function"] == {
        "name": "search_library",
        "arguments": '{"query": "x"}',
    }
    assert body["messages"][3] == {
        "role": "tool",
        "tool_call_id": "abc123def",
        "name": "search_library",
        "content": '{"passages": []}',
    }


async def test_one_usage_row_is_recorded_with_task_and_paper(router: MockRouter) -> None:
    import uuid

    paper_id = uuid.uuid4()
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "hi"}), chunk({}, finish_reason="stop"), usage_chunk(10, 4)
        )
    )
    harness = Harness()
    await harness.collect(paper_id=paper_id)
    assert len(harness.usage.records) == 1
    record = harness.usage.records[0]
    assert record.task is LlmTask.CHAT and record.paper_id == paper_id
    assert record.usage.input_tokens == 10 and record.usage.output_tokens == 4
    assert record.usage.cached is False


async def test_early_close_records_the_usage_of_what_was_produced(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "first "}),
            chunk({"content": "second "}),
            chunk({"content": "third"}),
            chunk({}, finish_reason="stop"),
            usage_chunk(50, 8),
        )
    )
    harness = Harness()
    stream = harness.stream()
    first = await stream.__anext__()
    assert isinstance(first, TextDelta) and first.text == "first "
    await stream.aclose()  # the consumer stops early
    assert len(harness.usage.records) == 1
    record = harness.usage.records[0]
    assert record.task is LlmTask.CHAT
    # The provider usage never arrived (the stream was cut before the usage chunk), so the
    # tokens already produced are counted locally and marked estimated.
    assert record.usage.output_tokens > 0


# --- retries and errors --------------------------------------------------------------------------


async def test_429_before_the_first_chunk_is_retried(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": {"message": "rate limited"}}),
            sse_response(
                chunk({"content": "after retry"}),
                chunk({}, finish_reason="stop"),
                usage_chunk(7, 3),
            ),
        ]
    )
    harness = Harness(max_attempts=3)
    events = await harness.collect()
    assert len(route.calls) == 2
    assert harness.sleeps.calls, "the backoff sleep ran (on the fake clock)"
    assert [t.text for t in events if isinstance(t, TextDelta)] == ["after retry"]
    assert isinstance(events[-1], StreamEnd)
    assert len(harness.usage.records) == 1  # only the successful attempt is recorded


async def test_unavailable_after_the_retry_budget_raises_llm_unavailable(
    router: MockRouter,
) -> None:
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(429, json={"error": {"message": "rate limited"}})
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.collect()
    assert harness.usage.records == []  # no 2xx was ever received


async def test_permanent_error_before_the_first_event_is_llm_error_not_retried(
    router: MockRouter,
) -> None:
    route = router.post(CHAT_URL).mock(
        return_value=httpx.Response(400, json={"error": {"message": f"bad request {API_KEY}"}})
    )
    harness = Harness()
    with pytest.raises(LlmError) as exc_info:
        await harness.collect()
    assert len(route.calls) == 1
    full = "".join(traceback.format_exception(exc_info.value))
    assert API_KEY not in full
    assert harness.usage.records == []


async def test_error_mid_stream_is_not_retried_and_is_scrubbed(router: MockRouter) -> None:
    # An SSE error chunk after a yielded text delta: litellm raises mid-stream, with the key in
    # the provider message.
    body = (
        sse_body(chunk({"content": "partial "}))
        + b"data: "
        + json.dumps({"error": {"message": f"stream broken {API_KEY}"}}).encode()
        + b"\n\n"
        + b"data: [DONE]\n\n"
    )
    route = router.post(CHAT_URL).mock(
        return_value=httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=body
        )
    )
    harness = Harness(max_attempts=4)
    seen: list[Any] = []
    with pytest.raises(LlmError) as exc_info:
        async for event in harness.stream():
            seen.append(event)
    assert [t.text for t in seen if isinstance(t, TextDelta)] == ["partial "]
    assert len(route.calls) == 1, "no retry after the first event"
    full = "".join(traceback.format_exception(exc_info.value))
    assert API_KEY not in full
    # What was produced before the failure is still recorded.
    assert len(harness.usage.records) == 1
    assert harness.usage.records[0].usage.output_tokens > 0


# --- the throttle slot spans the whole stream -----------------------------------------------------


async def test_the_throttle_slot_is_held_for_the_hole_stream(router: MockRouter) -> None:
    from contextlib import asynccontextmanager

    order: list[str] = []

    class RecordingThrottle(LlmThrottle):
        @asynccontextmanager
        async def slot(self, provider: str, *, max_parallel: int, requests_per_s: float) -> Any:
            order.append("slot-enter")
            try:
                async with super().slot(
                    provider, max_parallel=max_parallel, requests_per_s=requests_per_s
                ):
                    yield
            finally:
                order.append("slot-exit")

    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "one "}),
            chunk({"content": "two"}),
            chunk({}, finish_reason="stop"),
            usage_chunk(4, 2),
        )
    )
    harness = Harness()
    harness.client._throttle = RecordingThrottle(
        clock=harness.clock, sleep=harness.sleeps, default_rate_per_s=1000.0
    )
    events: list[Any] = []
    async for event in harness.stream():
        order.append("event")
        events.append(event)
    # The slot is released before the trailing StreamEnd is yielded (a consumer stopping
    # there holds nothing).
    assert order == ["slot-enter", "event", "event", "slot-exit", "event"]
    assert isinstance(events[-1], StreamEnd)


# --- review round 2: S1-S7 ------------------------------------------------------------------------


def _error_sse(*chunks: dict[str, Any]) -> bytes:
    return (
        sse_body(*chunks)
        + b"data: "
        + json.dumps({"error": {"message": f"boom {API_KEY}"}}).encode()
        + b"\n\n"
        + b"data: [DONE]\n\n"
    )


async def test_retry_after_a_partial_stream_resets_state_and_records_the_failed_attempt(
    router: MockRouter,
) -> None:
    """S1: a mid-stream failure after a tool-call chunk, then a success: the retry must not
    reuse the partial stream's assembled arguments, and the failed attempt's (estimated) usage
    is recorded because the provider bills it."""
    call = tool_call_fragment(0, "abc123def", "search_library", '{"query": "x"}')
    route = router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_error_sse(chunk({"tool_calls": [call]})),
            ),
            sse_response(
                chunk({"tool_calls": [call]}),
                chunk({}, finish_reason="tool_calls"),
                usage_chunk(30, 20),
            ),
        ]
    )
    harness = Harness(max_attempts=3)
    events = await harness.collect()
    assert len(route.calls) == 2
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert len(calls) == 1
    assert calls[0].call.arguments_json == '{"query": "x"}', "not doubled by the retry"
    assert isinstance(events[-1], StreamEnd) and events[-1].finish_reason == "tool_calls"
    assert len(harness.usage.records) == 2, "the failed attempt and the successful one"
    failed, succeeded = harness.usage.records
    assert failed.task is LlmTask.CHAT and failed.usage.output_tokens > 0
    assert succeeded.usage.input_tokens == 30 and succeeded.usage.output_tokens == 20


async def test_stopping_after_stream_end_holds_no_slot_and_records_once(router: MockRouter) -> None:
    """S3: a consumer that stops after StreamEnd without closing the generator holds no
    throttle slot (a second stream runs immediately at max_parallel=1) and exactly one usage
    row exists."""
    runtime = LlmRuntimeSettings(max_parallel=1, requests_per_s=1000.0)

    class SlowReader:
        async def load(self) -> LlmRuntimeSettings:
            return runtime

    harness = Harness()
    harness.client._reader = SlowReader()
    route = router.post(CHAT_URL).mock(
        side_effect=[
            sse_response(
                chunk({"content": "one"}), chunk({}, finish_reason="stop"), usage_chunk(5, 2)
            ),
            sse_response(
                chunk({"content": "two"}), chunk({}, finish_reason="stop"), usage_chunk(6, 3)
            ),
        ]
    )
    gen = harness.stream()
    seen: list[Any] = []
    async for event in gen:
        seen.append(event)
        if isinstance(event, StreamEnd):
            break
    assert isinstance(seen[-1], StreamEnd)
    gate = harness.throttle.gate("mistral")
    assert gate.active == 0, "the slot was released before the StreamEnd was yielded"
    assert len(harness.usage.records) == 1
    second = [event async for event in harness.stream()]
    assert isinstance(second[-1], StreamEnd), "the second stream did not block on the first"
    assert len(route.calls) == 2
    assert len(harness.usage.records) == 2
    await gen.aclose()
    assert len(harness.usage.records) == 2, "closing after StreamEnd does not record twice"


async def test_early_close_closes_the_provider_stream(
    router: MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S2: closing the consumer closes the provider stream (CustomStreamWrapper.aclose)."""
    import litellm

    real_acompletion = litellm.acompletion
    closed: list[bool] = []

    class SpyStream:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def __aiter__(self) -> Any:
            return self._inner.__aiter__()

        async def aclose(self) -> None:
            closed.append(True)
            await self._inner.aclose()

    async def spy(**kwargs: Any) -> Any:
        return SpyStream(await real_acompletion(**kwargs))

    monkeypatch.setattr(litellm, "acompletion", spy)
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "first "}),
            chunk({"content": "second"}),
            chunk({}, finish_reason="stop"),
            usage_chunk(9, 4),
        )
    )
    harness = Harness()
    stream = harness.stream()
    first = await stream.__anext__()
    assert isinstance(first, TextDelta)
    await stream.aclose()
    assert closed == [True], "the provider stream was closed on early close"
    assert len(harness.usage.records) == 1


async def test_anyio_cancellation_still_records_the_usage(
    router: MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S4: an anyio level-triggered cancellation mid-stream must not lose the usage row (the
    recording is shielded)."""
    from types import SimpleNamespace

    import anyio
    import litellm

    def mk(content: str | None = None, finish: str | None = None) -> Any:
        delta = SimpleNamespace(content=content, reasoning_content=None, tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason=finish, delta=delta)], usage=None
        )

    async def fake_acompletion(**kwargs: Any) -> Any:
        async def gen() -> Any:
            yield mk(content="partial ")
            await asyncio.sleep(5)
            yield mk(finish="stop")

        return gen()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)

    class AwaitingUsageRecorder:
        """A recorder that suspends before recording — without the shield this await is
        cancelled and no row is written."""

        def __init__(self, inner: RecordingUsageRecorder) -> None:
            self.inner = inner

        @property
        def records(self) -> list[Any]:
            return self.inner.records

        async def record(self, **kwargs: Any) -> None:
            await asyncio.sleep(0.01)
            await self.inner.record(**kwargs)

    harness = Harness()
    harness.client._usage = AwaitingUsageRecorder(harness.usage)
    with anyio.move_on_after(0.1):
        async for _event in harness.stream():
            pass
    assert len(harness.usage.records) == 1, "the shielded recording survived the cancellation"
    assert harness.usage.records[0].usage.output_tokens > 0


async def test_recorder_failure_is_logged_and_never_escapes(
    router: MockRouter, caplog: Any
) -> None:
    """S4b: a recorder that raises must not escape the generator (full consumption or close),
    and the error is logged."""

    class FailingUsage:
        async def record(self, **kwargs: Any) -> None:
            raise RuntimeError("db down")

    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "x"}), chunk({}, finish_reason="stop"), usage_chunk(5, 2)
        )
    )
    harness = Harness()
    harness.client._usage = FailingUsage()
    with caplog.at_level("WARNING"):
        events = [event async for event in harness.stream()]
    assert isinstance(events[-1], StreamEnd), "no exception escaped the generator"
    assert any("usage recording failed" in r.message for r in caplog.records)
    # early close with the failing recorder
    caplog.clear()
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "y"}), chunk({}, finish_reason="stop"), usage_chunk(4, 1)
        )
    )
    stream = harness.stream()
    await stream.__anext__()
    with caplog.at_level("WARNING"):
        await stream.aclose()
    assert any("usage recording failed" in r.message for r in caplog.records)


async def test_the_last_usage_chunk_wins(router: MockRouter) -> None:
    """S5: cumulative usage chunks — the final one is recorded, not the first."""
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "hello"}),
            usage_chunk(100, 1),
            chunk({}, finish_reason="stop"),
            usage_chunk(100, 40),
        )
    )
    harness = Harness()
    events = await harness.collect()
    end = events[-1]
    assert isinstance(end, StreamEnd)
    assert end.usage.input_tokens == 100 and end.usage.output_tokens == 40
    assert not end.usage_estimated
    assert harness.usage.records[0].usage.output_tokens == 40


async def test_estimated_usage_counts_the_tool_schemas_and_reasoning(
    router: MockRouter, caplog: Any
) -> None:
    """S6: with no provider usage chunk, the local count includes the tool schemas in the input
    tokens and the (never-yielded) reasoning text in the output tokens, and a line is logged."""
    import litellm

    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"reasoning_content": "thinking hard " * 40}),
            chunk({"content": "the answer"}),
            chunk({}, finish_reason="stop"),
        )
    )
    harness = Harness()
    with caplog.at_level("INFO"):
        events = await harness.collect()
    end = events[-1]
    assert isinstance(end, StreamEnd) and end.usage_estimated
    assert any("counted locally" in r.message for r in caplog.records)
    request_messages = [
        {"role": "system", "content": "You are paperz's assistant."},
        {"role": "user", "content": "What masking ratio does BERT use?"},
    ]
    tools: Any = [
        {
            "type": "function",
            "function": {
                "name": "search_library",
                "description": "Search the library.",
                "parameters": TOOLS[0].parameters,
            },
        }
    ]
    messages_only = litellm.token_counter(
        model="mistral/mistral-large-4", messages=request_messages
    )
    with_tools = litellm.token_counter(
        model="mistral/mistral-large-4", messages=request_messages, tools=tools, tool_choice="auto"
    )
    assert with_tools > messages_only, "the schemas must count (13 vs 1353 in the review)"
    assert end.usage.input_tokens == with_tools
    reasoning_tokens = litellm.token_counter(
        model="mistral/mistral-large-4", text="thinking hard " * 40
    )
    assert end.usage.output_tokens >= reasoning_tokens, "the reasoning is billed as output"


async def test_fragments_with_a_new_id_at_a_used_index_start_a_new_call(router: MockRouter) -> None:
    """S7: two complete calls sharing index 0 but with different ids become two calls."""
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk(
                {
                    "tool_calls": [
                        tool_call_fragment(0, "aaa111bbb", "search_library", '{"query": "x"}'),
                        tool_call_fragment(0, "ccc222ddd", "get_paper", '{"paper": "k"}'),
                    ]
                }
            ),
            chunk({}, finish_reason="tool_calls"),
            usage_chunk(9, 9),
        )
    )
    events = await Harness().collect()
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert [(c.call.name, c.call.arguments_json) for c in calls] == [
        ("search_library", '{"query": "x"}'),
        ("get_paper", '{"paper": "k"}'),
    ]


async def test_fragments_without_index_get_separate_slots(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk(
                {
                    "tool_calls": [
                        tool_call_fragment(None, "id001aaa", "search_library", '{"a": 1}'),
                        tool_call_fragment(None, "id002bbb", "get_paper", '{"b": 2}'),
                    ]
                }
            ),
            chunk({}, finish_reason="tool_calls"),
            usage_chunk(9, 9),
        )
    )
    events = await Harness().collect()
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert len(calls) == 2
    assert {c.call.call_id for c in calls} == {"id001aaa", "id002bbb"}
    assert sorted(c.call.arguments_json for c in calls) == ['{"a": 1}', '{"b": 2}']


async def test_empty_arguments_become_empty_object_and_missing_id_is_synthesized(
    router: MockRouter,
) -> None:
    """S7: a call with empty arguments gets ``{}`` and a missing id gets a synthesized one."""
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"tool_calls": [tool_call_fragment(3, None, "search_library", "")]}),
            chunk({}, finish_reason="tool_calls"),
            usage_chunk(9, 9),
        )
    )
    events = await Harness().collect()
    calls = [e for e in events if isinstance(e, ToolCallRequest)]
    assert len(calls) == 1
    assert calls[0].call.arguments_json == "{}"
    assert calls[0].call.call_id == "call_3"


async def test_no_phantom_usage_row_when_a_later_attempt_gets_no_response(
    router: MockRouter,
) -> None:
    """N2: a partial 2xx stream (tool-call chunk, no yielded event) then a 429 before any
    chunk — exactly one row, no phantom (43,0); and 429 first, then a partial 2xx stream —
    also exactly one (the partial attempt's)."""
    call = tool_call_fragment(0, "abc123def", "search_library", '{"query": "x"}')
    router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_error_sse(chunk({"tool_calls": [call]})),
            ),
            httpx.Response(429, json={"error": {"message": "rate limited"}}),
        ]
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.collect()
    assert len(harness.usage.records) == 1, "no phantom (43,0) row for the 429 attempt"
    assert harness.usage.records[0].usage.output_tokens > 0

    router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(429, json={"error": {"message": "rate limited"}}),
            httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_error_sse(chunk({"tool_calls": [call]})),
            ),
        ]
    )
    harness2 = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness2.collect()
    assert len(harness2.usage.records) == 1, "only the partial 2xx attempt is recorded"


async def test_thinking_blocks_only_reasoning_is_counted(router: MockRouter) -> None:
    """S6 nit: reasoning arriving only as thinking_blocks is billed as output too."""
    import litellm

    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"thinking_blocks": [{"type": "thinking", "thinking": "block reasoning " * 30}]}),
            chunk({"content": "answer"}),
            chunk({}, finish_reason="stop"),
        )
    )
    harness = Harness()
    events = await harness.collect()
    end = events[-1]
    assert isinstance(end, StreamEnd) and end.usage_estimated
    blocks_tokens = litellm.token_counter(
        model="mistral/mistral-large-4", text="block reasoning " * 30
    )
    assert end.usage.output_tokens >= blocks_tokens, "thinking_blocks count as billed output"


# --- the on_usage callback ------------------------------------------------------------------------


async def test_on_usage_called_once_on_completion_and_matches_the_recorded_row(
    router: MockRouter,
) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "hi"}), chunk({}, finish_reason="stop"), usage_chunk(10, 4)
        )
    )
    harness = Harness()
    seen: list[tuple[LlmUsage, bool]] = []
    events = await harness.collect(on_usage=lambda u, est: seen.append((u, est)))
    assert len(seen) == 1
    usage, estimated = seen[0]
    assert estimated is False
    assert usage.input_tokens == 10 and usage.output_tokens == 4
    assert isinstance(events[-1], StreamEnd) and events[-1].usage == usage
    assert len(harness.usage.records) == 1 and harness.usage.records[0].usage == usage
    assert usage.cost_usd == harness.usage.records[0].usage.cost_usd


async def test_on_usage_called_once_on_early_close_with_the_partial_row(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "first "}),
            chunk({"content": "second "}),
            chunk({}, finish_reason="stop"),
            usage_chunk(50, 8),
        )
    )
    harness = Harness()
    seen: list[tuple[LlmUsage, bool]] = []
    stream = harness.stream(on_usage=lambda u, est: seen.append((u, est)))
    first = await stream.__anext__()
    assert isinstance(first, TextDelta)
    await stream.aclose()  # the consumer stops before the usage chunk
    assert len(seen) == 1
    usage, estimated = seen[0]
    assert estimated is True  # the provider usage never arrived: counted locally
    assert usage.output_tokens > 0
    assert len(harness.usage.records) == 1 and harness.usage.records[0].usage == usage


async def test_on_usage_called_once_on_mid_stream_failure(router: MockRouter) -> None:
    body = (
        sse_body(chunk({"content": "partial "}))
        + b"data: "
        + json.dumps({"error": {"message": "stream broken"}}).encode()
        + b"\n\n"
        + b"data: [DONE]\n\n"
    )
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=body
        )
    )
    harness = Harness(max_attempts=4)
    seen: list[tuple[LlmUsage, bool]] = []
    with pytest.raises(LlmError):
        async for _event in harness.stream(on_usage=lambda u, est: seen.append((u, est))):
            pass
    assert len(seen) == 1
    usage, estimated = seen[0]
    assert estimated is True and usage.output_tokens > 0
    assert len(harness.usage.records) == 1 and harness.usage.records[0].usage == usage


async def test_on_usage_fires_per_recorded_attempt_of_a_retry_and_totals_match(
    router: MockRouter,
) -> None:
    call = tool_call_fragment(0, "abc123def", "search_library", '{"query": "x"}')
    router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content=_error_sse(chunk({"tool_calls": [call]})),
            ),
            sse_response(
                chunk({"tool_calls": [call]}),
                chunk({}, finish_reason="tool_calls"),
                usage_chunk(30, 20),
            ),
        ]
    )
    harness = Harness(max_attempts=3)
    seen: list[tuple[LlmUsage, bool]] = []
    await harness.collect(on_usage=lambda u, est: seen.append((u, est)))
    assert len(harness.usage.records) == 2  # the failed partial attempt and the success
    assert len(seen) == 2  # once per recorded attempt
    assert [u for u, _ in seen] == [record.usage for record in harness.usage.records]
    assert sum(u.cost_usd or 0.0 for u, _ in seen) == pytest.approx(
        sum(record.usage.cost_usd or 0.0 for record in harness.usage.records)
    )


async def test_on_usage_not_called_when_no_response_was_received(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(429, json={"error": {"message": "rate limited"}})
    )
    harness = Harness(max_attempts=2)
    seen: list[tuple[LlmUsage, bool]] = []
    with pytest.raises(LlmUnavailable):
        await harness.collect(on_usage=lambda u, est: seen.append((u, est)))
    assert seen == [] and harness.usage.records == []


async def test_on_usage_never_raises_into_the_client(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        return_value=sse_response(
            chunk({"content": "hi"}), chunk({}, finish_reason="stop"), usage_chunk(10, 4)
        )
    )

    def broken_callback(usage: LlmUsage, estimated: bool) -> None:
        raise RuntimeError("callback boom")

    harness = Harness()
    events = await harness.collect(on_usage=broken_callback)  # must not break the stream
    assert isinstance(events[-1], StreamEnd)
    assert len(harness.usage.records) == 1
