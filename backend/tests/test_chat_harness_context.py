"""The context builder's tests (lane C2, harness rule 11): history stubs, verbatim answers with
valid role sequences for every turn status, the token estimate (tool schemas included) and
compaction (oldest stubs first - arguments blanked - then the oldest turns, then the current turn's
older results, the latest step's kept whole)."""

import uuid
from dataclasses import replace

import pytest

from paperz.chat.harness.context import (
    OMITTED_STUB,
    ContextBuilder,
    estimate_message_tokens,
    estimate_tokens,
    stub_for_tool_call,
)
from paperz.contracts.chat import (
    BUDGETS,
    ChatScope,
    Evidence,
    StepRecord,
    ToolCallRecord,
    TranscriptTurn,
    TurnStatus,
)
from paperz.contracts.llm import ChatToolCall, ChatTurnMessage

SYSTEM = ChatTurnMessage(role="system", content="system prompt " * 10)
BUDGET = BUDGETS[ChatScope.LIBRARY]
SCHEMAS = '{"name": "search_library", "parameters": {"type": "object", "properties": {}}}'


def _record(
    name: str,
    summary: str,
    evidence: list[Evidence],
    arguments: dict[str, object] | None = None,
) -> ToolCallRecord:
    return ToolCallRecord(
        call_id=f"call-{name}",
        tool_name=name,
        arguments=arguments if arguments is not None else {"paper": "devlin2019bert"},
        result={"text": "x"},
        evidence=evidence,
        summary=summary,
    )


def _turn(
    user: str,
    answer: str,
    records: list[ToolCallRecord],
    status: TurnStatus = TurnStatus.COMPLETED,
    step_texts: list[str] | None = None,
) -> TranscriptTurn:
    texts = step_texts if step_texts is not None else [answer]
    steps = [
        StepRecord(step=i + 1, text=text, tool_calls=[record] if record else [])
        for i, (text, record) in enumerate(zip(texts, records, strict=False))
    ]
    return TranscriptTurn(
        turn_id=uuid.uuid4(),
        user_content=user,
        assistant_content=answer,
        status=status,
        steps=steps,
    )


def _evidence() -> list[Evidence]:
    return [
        Evidence(
            paper_id=uuid.uuid4(),
            citation_key="devlin2019bert",
            page_from=4,
            page_to=6,
            kind="passage",
        )
    ]


def _assert_valid_role_sequence(messages: list[ChatTurnMessage]) -> None:
    """The provider-ordering rules: no two user messages in a row, no user right after a tool,
    no two assistant messages in a row, every tool message preceded by its assistant call."""
    for index, message in enumerate(messages):
        if index == 0:
            assert message.role == "system"
            continue
        previous = messages[index - 1]
        assert not (message.role == "user" and previous.role == "user"), (index, messages)
        assert not (message.role == "user" and previous.role == "tool"), (index, messages)
        assert not (message.role == "assistant" and previous.role == "assistant"), (index, messages)
        if message.role == "tool":
            assert previous.role == "assistant" and previous.tool_calls, (index, messages)
            assert any(call.call_id == message.tool_call_id for call in previous.tool_calls)


def test_history_turn_is_user_steps_stubs_and_a_final_answer() -> None:
    record = _record("read_paper", "pp. 4-6", _evidence())
    builder = ContextBuilder(SYSTEM, SCHEMAS)
    builder.add_history_turn(_turn("What ratio?", "15% [@devlin2019bert, p. 4].", [record]))
    builder.set_user_message("And the why?")
    builder.append_assistant("", ())
    messages = builder.build(BUDGET)
    _assert_valid_role_sequence(messages)
    assert [m.role for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
        "assistant",
    ]
    assert messages[1].content == "What ratio?"
    assert messages[2].tool_calls[0].name == "read_paper"  # the tool step's calls
    stub = messages[3]
    assert stub.role == "tool" and stub.tool_call_id == "call-read_paper"
    assert "read_paper" in stub.content and "@devlin2019bert" in stub.content
    assert "pp. 4-6" in stub.content
    assert "Call read_paper again" in stub.content
    assert messages[4].content == "15% [@devlin2019bert, p. 4]."  # the final answer, verbatim
    assert messages[5].content == "And the why?"


def test_tool_step_with_text_does_not_duplicate_the_answer() -> None:
    # a tool step that also produced text, then the answer step: the answer text appears once
    record = _record("read_paper", "pp. 4-6", _evidence())
    turn = _turn(
        "q",
        "Let me check.\n\nBERT masks 15%.",
        [record, None],  # type: ignore[list-item]
        step_texts=["Let me check.", "BERT masks 15%."],
    )
    builder = ContextBuilder(SYSTEM)
    builder.add_history_turn(turn)
    builder.set_user_message("next question")
    messages = builder.build(BUDGET)
    _assert_valid_role_sequence(messages)
    assert [m.role for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]
    # the answer appears exactly once, in the final assistant message
    assert messages[4].content == "Let me check.\n\nBERT masks 15%."
    assert sum("Let me check." in m.content for m in messages) == 1


@pytest.mark.parametrize(
    ("status", "answer", "expected_tail"),
    [
        (TurnStatus.COMPLETED, "the answer", "the answer"),
        (TurnStatus.COMPLETED, "", "(no answer)"),
        (TurnStatus.CANCELLED, "partial text", "partial text"),
        (TurnStatus.CANCELLED, "", "(stopped before answering)"),
        (TurnStatus.FAILED, "", "(failed before answering)"),
        (TurnStatus.BUDGET_EXHAUSTED, "cut", "cut"),
    ],
)
def test_every_history_turn_ends_with_an_assistant_message(
    status: TurnStatus, answer: str, expected_tail: str
) -> None:
    builder = ContextBuilder(SYSTEM)
    builder.add_history_turn(_turn("q", answer, [], status=status))
    builder.set_user_message("next")
    messages = builder.build(BUDGET)
    _assert_valid_role_sequence(messages)
    assert [m.role for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[2].content == expected_tail


def test_cancelled_turn_with_a_tool_step_ends_with_the_partial_assistant() -> None:
    record = _record("read_paper", "pp. 4-6", _evidence())
    turn = _turn(
        "q",
        "Let me check.\n\npartial of the next step",
        [record],
        status=TurnStatus.CANCELLED,
        step_texts=["Let me check."],
    )
    builder = ContextBuilder(SYSTEM)
    builder.add_history_turn(turn)
    builder.set_user_message("next")
    messages = builder.build(BUDGET)
    _assert_valid_role_sequence(messages)
    assert [m.role for m in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "assistant",
        "user",
    ]
    # the cancelled turn's partial answer (including the unrecorded step's text), verbatim
    assert messages[4].content == "Let me check.\n\npartial of the next step"


def test_stub_without_evidence_names_the_tool() -> None:
    record = _record("get_my_notes", "no note", [])
    stub = stub_for_tool_call(record)
    assert "get_my_notes" in stub and "no note" in stub


def test_estimate_tokens_includes_the_tool_schemas_once() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("a" * 400) == 100
    message = ChatTurnMessage(role="assistant", content="x" * 40, tool_calls=())
    assert estimate_message_tokens(message) == 10
    builder = ContextBuilder(SYSTEM, SCHEMAS)
    builder.set_user_message("q")
    messages = builder.build(BUDGET)
    with_schemas = sum(estimate_message_tokens(m) for m in messages) + estimate_tokens(SCHEMAS)
    plain = ContextBuilder(SYSTEM)
    plain.set_user_message("q")
    without = sum(estimate_message_tokens(m) for m in plain.build(BUDGET))
    assert with_schemas - without == estimate_tokens(SCHEMAS)
    # the schema tokens push the context over a ceiling that the messages alone fit under
    tight = replace(BUDGET, max_input_tokens_per_step=without)
    assert plain.build(tight)  # fits exactly
    _, still_over = builder.compact_current(tight)
    assert still_over is True  # over the ceiling even with nothing to stub


def test_compaction_reduces_the_oldest_stubs_first_and_blanks_the_arguments() -> None:
    big_args: dict[str, object] = {"text": "x" * 20_000}  # a propose_note-sized payload
    propose = _record("propose_note", "proposed", [], arguments=big_args)
    read = _record("read_paper", "pp. 1-2", _evidence(), arguments={"paper": "k1"})
    turn1 = _turn("q1", "a1", [propose], step_texts=["a1"])  # the oldest turn
    turn2 = _turn("q2", "a2", [read], step_texts=["a2"])
    builder = ContextBuilder(SYSTEM)
    builder.add_history_turn(turn1)
    builder.add_history_turn(turn2)
    builder.set_user_message("q3")
    full = builder.build(BUDGET)
    full_tokens = sum(estimate_message_tokens(m) for m in full)
    stubs = [i for i, m in enumerate(full) if m.role == "tool"]
    assert len(stubs) == 2

    # a ceiling that only fits after compacting the oldest stub (and its call arguments)
    ceiling = (
        full_tokens - (estimate_message_tokens(full[stubs[0]]) - estimate_tokens(OMITTED_STUB)) + 1
    )
    budget = replace(BUDGET, max_input_tokens_per_step=ceiling)
    compacted = builder.build(budget)
    _assert_valid_role_sequence(compacted)
    assert compacted[stubs[0]].content == OMITTED_STUB
    # the paired assistant call's arguments were stubbed too (the 20k payload is gone)
    assistant = compacted[stubs[0] - 1]
    assert assistant.role == "assistant" and assistant.tool_calls
    assert assistant.tool_calls[0].name == "propose_note"
    assert all(call.arguments_json == "{}" for call in assistant.tool_calls)
    # the newer stub is untouched
    assert compacted[stubs[1]].content != OMITTED_STUB
    assert "read_paper" in compacted[stubs[1]].content


def test_compaction_then_drops_the_oldest_turns() -> None:
    turn1 = _turn("q1 " * 50, "a1 " * 50, [_record("read_paper", "pp. 1-2", _evidence())])
    turn2 = _turn("q2 " * 50, "a2 " * 50, [_record("search_library", "2 passages", _evidence())])
    builder = ContextBuilder(SYSTEM)
    builder.add_history_turn(turn1)
    builder.add_history_turn(turn2)
    builder.set_user_message("q3")
    # a ceiling that only the system prompt and the current user message fit under
    small = estimate_message_tokens(SYSTEM) + estimate_tokens("q3") + 1
    budget = replace(BUDGET, max_input_tokens_per_step=small)
    messages = builder.build(budget)
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[1].content == "q3"
    # the stored transcript is never changed: the builder's history was compacted in memory only
    assert turn1.user_content.startswith("q1")


def test_compact_current_stubs_the_oldest_results_and_keeps_the_latest_step_whole() -> None:
    builder = ContextBuilder(SYSTEM)
    builder.set_user_message("q")
    call1 = ChatToolCall(call_id="call-1", name="read_big", arguments_json="{}")
    call2 = ChatToolCall(call_id="call-2", name="read_big", arguments_json="{}")
    builder.append_assistant("step one", (call1,))
    builder.append_tool("call-1", "read_big", "R" * 4000)
    builder.append_assistant("step two", (call2,))
    builder.append_tool("call-2", "read_big", "S" * 4000)
    ceiling = (
        estimate_message_tokens(SYSTEM)
        + estimate_tokens("q")
        + 2 * estimate_tokens("R" * 4000)
        - 500
    )
    budget = replace(BUDGET, max_input_tokens_per_step=ceiling)
    messages, still_over = builder.compact_current(budget)
    assert still_over is False  # one stub was enough
    current_tools = [m for m in messages if m.role == "tool"]
    assert len(current_tools) == 2
    assert current_tools[0].content == OMITTED_STUB  # the older step's result
    assert current_tools[1].content == "S" * 4000  # the latest step's result stayed whole
    _assert_valid_role_sequence(messages)
    # still over even with everything stubbable: reported to the caller (the loop wraps up)
    tiny = replace(BUDGET, max_input_tokens_per_step=10)
    _, still_over = builder.compact_current(tiny)
    assert still_over is True
