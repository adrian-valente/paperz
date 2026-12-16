"""The turn's usage accounting on interruption (lane C2b): a stopped, time-cut, closed or
mid-stream-failed step's usage still counts in the turn (via the client's ``on_usage`` callback),
so a stopped single-step answer is stored and shown with its cost, not 0. Also: a step's
on_usage reports are summed (retried calls), a late report is ignored, a client that never calls
on_usage is accounted from StreamEnd, and a failed step is recorded."""

import asyncio
from typing import Any

import pytest

from paperz.contracts import chat as chat_contracts
from paperz.contracts.chat import (
    BUDGETS,
    ChatBudget,
    ChatScope,
    TextDeltaFrame,
    TurnDone,
    TurnStatus,
)
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.llm import LlmError, LlmUsage, StreamEnd, TextDelta
from tests.test_chat_harness_support import (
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


async def test_stopped_single_step_answer_keeps_its_cost() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Partial "), 5.0, TextDelta("more")])
    handle = await start_turn(env, conversation)
    async for frame in handle.events():
        if isinstance(frame, TextDeltaFrame):
            break
    await env.harness.cancel(handle.turn_id)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    # the stopped step's usage counts: the frame and the stored outcome carry its cost
    assert done.cost_usd == pytest.approx(env.llm.cost_per_call)
    assert done.input_tokens > 0 and done.output_tokens > 0
    turns = await env.store.transcript(conversation.id)
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None
    assert outcome.cost_usd == pytest.approx(env.llm.cost_per_call)
    assert outcome.input_tokens > 0 and outcome.output_tokens > 0
    # ... and so does the interrupted step's record
    assert turns[0].steps[0].cost_usd == pytest.approx(env.llm.cost_per_call)
    assert turns[0].steps[0].input_tokens > 0 and turns[0].steps[0].output_tokens > 0


async def test_time_budget_cut_keeps_the_cut_steps_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        chat_contracts.BUDGETS, ChatScope.LIBRARY, _budget(max_turn_seconds=0.2, max_steps=6)
    )
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("partial "), 1.0, TextDelta("never")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.BUDGET_EXHAUSTED
    assert done.cost_usd == pytest.approx(env.llm.cost_per_call)
    turns = await env.store.transcript(conversation.id)
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.cost_usd == pytest.approx(env.llm.cost_per_call)


async def test_aclose_keeps_the_running_turns_cost() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Hello "), 5.0, TextDelta("world")])
    handle = await start_turn(env, conversation)
    await asyncio.sleep(0.05)
    await env.harness.aclose()
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.CANCELLED
    assert done.cost_usd == pytest.approx(env.llm.cost_per_call)
    turns = await env.store.transcript(conversation.id)
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.cost_usd == pytest.approx(env.llm.cost_per_call)


async def test_model_error_after_text_keeps_the_partial_usage() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Partial "), LlmError("boom")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.FAILED
    assert done.cost_usd == pytest.approx(env.llm.cost_per_call)
    assert done.output_tokens > 0
    # the failed step is recorded with its partial text and its usage
    turns = await env.store.transcript(conversation.id)
    assert len(turns[0].steps) == 1
    assert turns[0].steps[0].text == "Partial "
    assert turns[0].steps[0].cost_usd == pytest.approx(env.llm.cost_per_call)
    assert turns[0].steps[0].input_tokens > 0 and turns[0].steps[0].output_tokens > 0


class _RetryingClient(FakeLlmClient):
    """Reports two usages before StreamEnd, like a retried call (a failed attempt + success)."""

    def stream_chat(self, **kwargs: Any) -> Any:
        on_usage = kwargs.pop("on_usage", None)
        inner = super().stream_chat(**kwargs, on_usage=None)

        async def gen() -> Any:
            async for event in inner:
                if isinstance(event, StreamEnd) and on_usage is not None:
                    on_usage(
                        LlmUsage(model=self.model, input_tokens=5, output_tokens=2, cost_usd=0.002),
                        True,
                    )
                    on_usage(event.usage, event.usage_estimated)
                yield event

        return gen()


async def test_retried_call_sums_the_steps_usages_in_the_step_record() -> None:
    env = make_env(llm=_RetryingClient())
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Answer.")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    expected = 0.002 + env.llm.cost_per_call  # the failed attempt's partial + the success
    assert done.cost_usd == pytest.approx(expected)
    turns = await env.store.transcript(conversation.id)
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.cost_usd == pytest.approx(expected)
    assert turns[0].steps[0].cost_usd == pytest.approx(expected)  # summed, not just the first
    assert turns[0].steps[0].input_tokens > 5


class _LateReportingClient(FakeLlmClient):
    """Reports once more from a loop callback 50 ms after the stream closed (after aclose)."""

    def stream_chat(self, **kwargs: Any) -> Any:
        on_usage = kwargs.pop("on_usage", None)
        inner = super().stream_chat(**kwargs, on_usage=on_usage)

        async def gen() -> Any:
            try:
                async for event in inner:
                    yield event
            finally:
                if on_usage is not None:
                    asyncio.get_running_loop().call_later(
                        0.05,
                        on_usage,
                        LlmUsage(model=self.model, input_tokens=99, output_tokens=99, cost_usd=0.5),
                        True,
                    )

        return gen()


async def test_late_on_usage_report_is_logged_and_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    env = make_env(llm=_LateReportingClient())
    conversation = await new_conversation(env)
    # step 1 asks for a tool so step 2 runs; step 2 sleeps, so the late report (scheduled at
    # step 1's close) fires mid-turn
    env.llm.script_chat([tool_call("search_library", query="q")], [0.2, TextDelta("b")])
    handle = await start_turn(env, conversation)
    with caplog.at_level("WARNING", logger="paperz.chat.harness"):
        frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    # the late report is not counted (the step was already closed)
    assert done.cost_usd == pytest.approx(2 * env.llm.cost_per_call)
    assert any("after the step ended" in record.message for record in caplog.records)


class _NoCallbackClient(FakeLlmClient):
    """Never calls on_usage: the harness must account the step from StreamEnd."""

    def stream_chat(self, **kwargs: Any) -> Any:
        kwargs.pop("on_usage", None)
        return super().stream_chat(**kwargs)


async def test_client_without_on_usage_is_accounted_from_stream_end() -> None:
    env = make_env(llm=_NoCallbackClient())
    conversation = await new_conversation(env)
    env.llm.script_chat([TextDelta("Answer.")])
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    assert done.cost_usd == pytest.approx(env.llm.cost_per_call)
    assert done.input_tokens > 0 and done.output_tokens > 0
    turns = await env.store.transcript(conversation.id)
    assert turns[0].steps[0].cost_usd == pytest.approx(env.llm.cost_per_call)
    assert turns[0].steps[0].input_tokens > 0


async def test_completed_turn_cost_is_unchanged_and_not_double_counted() -> None:
    env = make_env()
    conversation = await new_conversation(env)
    env.llm.script_chat(
        [tool_call("search_library", query="q")],  # step 1 asks for a tool, so step 2 runs
        [TextDelta("Answer.")],
    )
    handle = await start_turn(env, conversation)
    frames = await collect(handle)
    done = frames[-1]
    assert isinstance(done, TurnDone) and done.status is TurnStatus.COMPLETED
    # two steps, one usage row each: on_usage and StreamEnd must not both count
    assert done.cost_usd == pytest.approx(2 * env.llm.cost_per_call)
    assert done.steps == 2
    turns = await env.store.transcript(conversation.id)
    outcome = env.store.turns[turns[0].turn_id].outcome
    assert outcome is not None and outcome.cost_usd == pytest.approx(2 * env.llm.cost_per_call)
    assert [step.cost_usd for step in turns[0].steps] == [
        pytest.approx(env.llm.cost_per_call),
        pytest.approx(env.llm.cost_per_call),
    ]
