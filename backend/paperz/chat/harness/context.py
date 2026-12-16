"""The context builder (harness rule 11): what each model step sees.

The context is, in order:

1. the **stable prefix**: the system prompt (with the scope header - the paper's citation key,
   title, TL;DR and outline for a paper chat - rendered at its end, delimited) - the tool schemas
   travel in the ``tools`` argument of ``stream_chat``, ahead of every message, so the prefix
   stays stable for provider caching; their tokens count towards the step's input estimate;
2. the **transcript of the earlier turns**: each turn's user message and its steps verbatim (the
   final answer included, never repeated across messages), with the tool results replaced by
   one-line stubs naming what was read ("read @key pp. 4-6; call read_paper again if needed").
   Every turn ends with an assistant message (its partial answer, or a "(stopped/failed before
   answering)" placeholder), so the role sequence stays valid for the provider: never two user
   messages in a row, never a user message right after a tool message, never two assistant
   messages in a row, and every tool message preceded by its assistant call;
3. the **current turn**: the user message, then the steps so far (assistant text and tool calls,
   with the real bounded tool results).

Each step has an input ceiling (``ChatBudget.max_input_tokens_per_step``). When the context is
over it, :meth:`ContextBuilder.build` compacts the history (oldest stubs first - also blanking
the paired tool-call arguments - then the oldest turns), and
:meth:`ContextBuilder.compact_current` stubs the current turn's oldest tool results (the latest
step's results stay whole); what is still over afterwards is the caller's signal to wrap the
answer up. The stored transcript is never changed.
"""

import json
from dataclasses import dataclass, field

from paperz.contracts.chat import ChatBudget, ToolCallRecord, TranscriptTurn, TurnStatus
from paperz.contracts.llm import ChatToolCall, ChatTurnMessage

__all__ = [
    "OMITTED_STUB",
    "ContextBuilder",
    "estimate_message_tokens",
    "estimate_tokens",
    "stub_for_tool_call",
]


#: Rough token estimate of a text: 4 characters per token (the same approximation the fakes use).
def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def estimate_message_tokens(message: ChatTurnMessage) -> int:
    """The token estimate of one message: its content plus its tool calls' arguments."""
    return estimate_tokens(message.content) + sum(
        estimate_tokens(call.arguments_json) for call in message.tool_calls
    )


def stub_for_tool_call(call: ToolCallRecord) -> str:
    """The one-line stub replacing a tool result in an earlier turn: what was read, and how to
    get the full text again."""
    what = call.summary or call.label or call.tool_name
    evidence = call.evidence[0] if call.evidence else None
    if evidence is not None:
        key = evidence.citation_key or str(evidence.paper_id)
        if evidence.page_from is not None and evidence.page_to is not None:
            pages = f"pp. {evidence.page_from}-{evidence.page_to}"
        elif evidence.page_from is not None:
            pages = f"p. {evidence.page_from}"
        else:
            pages = ""
        return (
            f"[Earlier in this conversation, {call.tool_name} returned @{key} {pages} ({what}). "
            f"Call {call.tool_name} again if you need the full text.]"
        )
    return (
        f"[Earlier in this conversation, {call.tool_name} ran ({what}). "
        f"Call {call.tool_name} again if you need the full result.]"
    )


#: What a compacted stub is reduced to.
OMITTED_STUB = "[Earlier tool result omitted; call the tool again if you need it.]"

#: The placeholder ending a history turn that produced no answer text.
_PLACEHOLDERS = {
    TurnStatus.CANCELLED: "(stopped before answering)",
    TurnStatus.FAILED: "(failed before answering)",
}


@dataclass
class _HistoryTurn:
    """One earlier turn's messages, with its tool-result stubs (and the assistant message each
    stub's call belongs to, so compaction can blank the arguments too)."""

    messages: list[ChatTurnMessage] = field(default_factory=list)
    stub_pairs: list[tuple[int, int]] = field(default_factory=list)


class ContextBuilder:
    """Builds the message list of one step, compacting the history when over the input ceiling."""

    def __init__(self, system: ChatTurnMessage, tool_schemas_json: str = "") -> None:
        self._system = system
        self._schemas_tokens = estimate_tokens(tool_schemas_json)
        self._history: list[_HistoryTurn] = []
        self._current: list[ChatTurnMessage] = []

    def add_history_turn(self, turn: TranscriptTurn) -> None:
        """Append one finished turn: the user message, then per tool step the assistant message
        (its calls) and one stub per tool result, then a final assistant message holding the
        turn's answer verbatim (or a placeholder when it produced none), so the turn always
        ends with an assistant message and no text is repeated across messages."""
        block = _HistoryTurn(messages=[ChatTurnMessage(role="user", content=turn.user_content)])
        for step in turn.steps:
            if not step.tool_calls:
                continue  # an answer-only step: its text is in the final assistant message
            calls = tuple(
                ChatToolCall(
                    call_id=call.call_id,
                    name=call.tool_name,
                    arguments_json=_arguments_json(call),
                )
                for call in step.tool_calls
            )
            assistant_index = len(block.messages)
            block.messages.append(ChatTurnMessage(role="assistant", content="", tool_calls=calls))
            for call in step.tool_calls:
                block.stub_pairs.append((len(block.messages), assistant_index))
                block.messages.append(
                    ChatTurnMessage(
                        role="tool",
                        content=stub_for_tool_call(call),
                        tool_call_id=call.call_id,
                        name=call.tool_name,
                    )
                )
        block.messages.append(
            ChatTurnMessage(
                role="assistant",
                content=turn.assistant_content or _PLACEHOLDERS.get(turn.status, "(no answer)"),
            )
        )
        self._history.append(block)

    def set_user_message(self, content: str) -> None:
        """The current turn's user message (the start of the current-turn part)."""
        self._current = [ChatTurnMessage(role="user", content=content)]

    def append_assistant(self, text: str, calls: tuple[ChatToolCall, ...]) -> None:
        self._current.append(ChatTurnMessage(role="assistant", content=text, tool_calls=calls))

    def append_tool(self, call_id: str, name: str, content: str) -> None:
        self._current.append(
            ChatTurnMessage(role="tool", content=content, tool_call_id=call_id, name=name)
        )

    def build(self, budget: ChatBudget) -> list[ChatTurnMessage]:
        """The messages of one step: prefix, compacted history, current turn. History compaction
        is permanent for this builder (the stored transcript is never touched)."""
        messages = self._all_messages()
        total = self._total(messages)
        if total <= budget.max_input_tokens_per_step:
            return messages
        ceiling = budget.max_input_tokens_per_step
        # oldest stubs first (blanking the paired tool-call arguments too)
        for block in self._history:
            for stub_index, assistant_index in block.stub_pairs:
                if total <= ceiling:
                    break
                total = self._compact_stub(block, stub_index, assistant_index, total)
            if total <= ceiling:
                break
        # then the oldest turns
        while total > ceiling and self._history:
            block = self._history.pop(0)
            total -= sum(estimate_message_tokens(m) for m in block.messages)
        return self._all_messages()

    def compact_current(self, budget: ChatBudget) -> tuple[list[ChatTurnMessage], bool]:
        """Build the step's messages (compacting the history first), then stub the current turn's
        oldest tool results (the latest step's results stay whole and every assistant/tool
        pairing is kept). Returns the messages and whether the context is still over the
        ceiling afterwards."""
        self.build(budget)  # history compaction first (permanent for this builder)
        ceiling = budget.max_input_tokens_per_step
        total = self._total(self._all_messages())
        if total > ceiling:
            last_calls = max(
                (
                    index
                    for index, message in enumerate(self._current)
                    if message.role == "assistant" and message.tool_calls
                ),
                default=None,
            )
            for index, message in enumerate(self._current):
                if total <= ceiling:
                    break
                if message.role != "tool" or (last_calls is not None and index > last_calls):
                    continue
                total -= estimate_message_tokens(message) - estimate_tokens(OMITTED_STUB)
                self._current[index] = message.model_copy(update={"content": OMITTED_STUB})
        messages = self._all_messages()
        return messages, self._total(messages) > ceiling

    def _all_messages(self) -> list[ChatTurnMessage]:
        messages = [self._system]
        for block in self._history:
            messages.extend(block.messages)
        messages.extend(self._current)
        return messages

    def _total(self, messages: list[ChatTurnMessage]) -> int:
        return self._schemas_tokens + sum(estimate_message_tokens(m) for m in messages)

    def _compact_stub(
        self, block: _HistoryTurn, stub_index: int, assistant_index: int, total: int
    ) -> int:
        stub = block.messages[stub_index]
        total -= estimate_message_tokens(stub) - estimate_tokens(OMITTED_STUB)
        block.messages[stub_index] = stub.model_copy(update={"content": OMITTED_STUB})
        assistant = block.messages[assistant_index]
        if assistant.tool_calls and assistant.tool_calls[0].arguments_json != "{}":
            total -= sum(
                estimate_tokens(call.arguments_json) for call in assistant.tool_calls
            ) - len(assistant.tool_calls)
            block.messages[assistant_index] = assistant.model_copy(
                update={
                    "tool_calls": tuple(
                        call.model_copy(update={"arguments_json": "{}"})
                        for call in assistant.tool_calls
                    )
                }
            )
        return total


def _arguments_json(call: ToolCallRecord) -> str:
    """The arguments of a stored tool call, as the model sent them (``ToolCallRecord`` keeps the
    parsed arguments; the stub round-trips them to the wire format)."""
    return json.dumps(call.arguments, separators=(",", ":"), default=str)
