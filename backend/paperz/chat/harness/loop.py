"""The turn loop (harness rules 3-6, 11): one model step at a time, its tool calls executed through
the registry, until the model answers without tools or a budget ends the turn.

Per step: stream ``llm.stream_chat`` (text deltas become ``text.delta`` frames, consecutive steps
separated by a blank line), collect the tool-call requests, run them through ``registry.execute``
in a task group (so a failing tool cancels its siblings) raced against the cancel event (Stop
interrupts the tools too), frame each call (``tool.started``/``tool.finished``), append the
assistant and tool messages to the context, and persist the step (``store.record_step``) and the
partial answer (``store.save_partial``). The stream is closed (``aclose``) on every exit path, so
the client records the usage even when the turn is stopped. No database session is held while
the model streams: the context, the prompt and the store calls all open short sessions between
steps.

Budgets (:data:`paperz.contracts.chat.BUDGETS`): steps, tool calls, cost, wall time (raced inside
the event loop, so a slow stream is cut at the deadline), input tokens per step (compaction).
On reaching one, one last step with ``tool_choice="none"`` - the instruction riding at the end of
the system message - answers with what was gathered, and the turn ends ``budget_exhausted`` with a
fixed "cut short" sentence appended to the answer. Stop keeps the partial text and ends
``cancelled``; a model failure ends ``failed`` with a scrubbed ``turn.error`` ("the model is
unavailable"); any other unexpected failure also ends ``failed``, with the real answer and
counters kept and a generic scrubbed message.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from time import monotonic
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.chat.harness.citations import check_citations
from paperz.chat.harness.context import ContextBuilder
from paperz.chat.harness.ledger import Ledger
from paperz.chat.harness.prompt import load_chat_template, render_chat_messages
from paperz.contracts import chat as chat_contract
from paperz.contracts.chat import (
    ChatEvent,
    ChatScope,
    ChatStore,
    CitationRecord,
    CitationsFrame,
    ConversationRecord,
    ProposalFrame,
    ProposalMode,
    StepRecord,
    TextDeltaFrame,
    ToolCallRecord,
    ToolContext,
    ToolError,
    ToolFinished,
    ToolRegistry,
    ToolResult,
    ToolStarted,
    ToolSurface,
    TurnDone,
    TurnErrorFrame,
    TurnOutcome,
    TurnStatus,
)
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import (
    ChatLlmClient,
    ChatStreamEvent,
    ChatToolCall,
    ChatTurnMessage,
    LlmError,
    LlmUnavailable,
    LlmUsage,
    PromptRepo,
    StreamEnd,
    TextDelta,
    ToolCallRequest,
)

__all__ = [
    "BUDGET_EXHAUSTED_HINT",
    "CUT_SHORT_NOTE",
    "FAILED_MESSAGE",
    "FINAL_CALL_TIMEOUT_S",
    "GENERIC_FAILED_MESSAGE",
    "FrameSink",
    "run_turn",
]

logger = logging.getLogger("paperz.chat.harness")

#: The instruction of the final no-tools step when a budget was reached (appended to the system
#: message of that call only, so no user message follows a tool message).
BUDGET_EXHAUSTED_HINT = (
    "You have reached the limit for this answer (steps, tool calls, cost or time). Answer now "
    "with what you have gathered, without calling any more tools, and say briefly that the "
    "answer was cut short."
)

#: Appended to a ``budget_exhausted`` answer (emitted as a ``text.delta`` and stored).
CUT_SHORT_NOTE = "*This answer was cut short: it reached its limit of steps, cost or time.*"

#: The scrubbed message of a ``turn.error`` frame for a model failure (never a stack trace).
FAILED_MESSAGE = "The model is unavailable; try again in a minute."

#: The scrubbed message of a ``turn.error`` frame for any other unexpected failure.
GENERIC_FAILED_MESSAGE = "Something went wrong; try again."

#: The final no-tools call is bounded by its own short timeout.
FINAL_CALL_TIMEOUT_S = 30.0


class FrameSink(Protocol):
    """What the loop needs from the turn runner: append one frame (it stamps the ``seq``)."""

    def emit(self, frame: ChatEvent) -> None: ...


class _Cancelled(Exception):
    """The turn is stopped while the model streams or the tools run."""


class _StreamDeadline(Exception):
    """The wall-clock budget expired while the model streamed."""


async def _aclose_stream(stream: AsyncIterator[ChatStreamEvent]) -> None:
    """Close the stream on every exit path, so the client's ``finally`` records the usage and
    releases the throttle slot at once (not at GC)."""
    aclose = getattr(stream, "aclose", None)
    if callable(aclose):
        await aclose()


async def _events(
    stream: AsyncIterator[ChatStreamEvent],
    cancel_event: asyncio.Event,
    deadline: float | None,
) -> AsyncIterator[ChatStreamEvent]:
    """Iterate the stream's events, racing each next event against the cancel event and the
    wall-clock deadline, so a Stop or an expired budget interrupts the stream promptly."""
    iterator = stream.__aiter__()
    while True:
        if cancel_event.is_set():
            raise _Cancelled
        nxt: asyncio.Future[Any] = asyncio.ensure_future(iterator.__anext__())
        stop: asyncio.Future[Any] = asyncio.ensure_future(cancel_event.wait())
        waiters: list[asyncio.Future[Any]] = [nxt, stop]
        timer: asyncio.Future[Any] | None = None
        if deadline is not None:
            timer = asyncio.ensure_future(asyncio.sleep(max(0.0, deadline - monotonic())))
            waiters.append(timer)
        done, _pending = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for loser in waiters:
            if loser not in done:
                loser.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await asyncio.gather(*[w for w in waiters if w is not nxt], return_exceptions=True)
        if nxt in done:
            try:
                event = nxt.result()
            except StopAsyncIteration:
                return
            yield event
        elif stop in done:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await nxt
            raise _Cancelled
        elif timer is not None and timer in done:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await nxt
            raise _StreamDeadline


def _sum_usages(usages: list[LlmUsage]) -> LlmUsage:
    """The summed usage of one step's reports (a retried call reports once per recorded attempt)."""
    return LlmUsage(
        model=usages[0].model,
        input_tokens=sum(u.input_tokens for u in usages),
        output_tokens=sum(u.output_tokens for u in usages),
        cost_usd=sum(u.cost_usd or 0.0 for u in usages),
    )


def _interrupted_record(registry: ToolRegistry, call: ChatToolCall) -> ToolCallRecord:
    """The stored record of a tool call that never finished (Stop or wall-clock cut)."""
    try:
        arguments = json.loads(call.arguments_json)
    except json.JSONDecodeError:
        arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    return ToolCallRecord(
        call_id=call.call_id,
        tool_name=call.name,
        arguments=arguments,
        result={
            "error": {
                "code": "cancelled",
                "message": "The turn was stopped before this call finished.",
            }
        },
        is_error=True,
        label=registry.describe(call.name, call.arguments_json),
        summary="cancelled",
        duration_ms=0,
    )


async def _execute_tool_calls(
    *,
    registry: ToolRegistry,
    ctx: ToolContext,
    sink: FrameSink,
    ledger: Ledger,
    builder: ContextBuilder,
    turn_id: UUID,
    calls: list[ChatToolCall],
    allowed: int,
    max_tool_calls: int,
    cancel_event: asyncio.Event,
    out_records: list[ToolCallRecord],
) -> list[ToolCallRecord]:
    """Run one step's tool calls through the registry - the independent ones concurrently in a
    task group, raced against the cancel event (Stop cancels the tools too) - and frame each call.
    Calls beyond the tool-call budget get an error result instead of running. A failure closes
    every open ``tool.started`` with an error ``tool.finished`` before propagating."""
    for call in calls:
        sink.emit(
            ToolStarted(
                seq=0,
                turn_id=turn_id,
                call_id=call.call_id,
                name=call.name,
                label=registry.describe(call.name, call.arguments_json),
            )
        )
    finished: set[str] = set()
    try:
        results = await _run_tool_group(registry, ctx, calls[:allowed], cancel_event)
        results.extend(
            (
                ToolResult(
                    error=ToolError(
                        code="tool_budget_exhausted",
                        message=(
                            f"The tool-call budget of this answer ({max_tool_calls} calls) is "
                            "used up; this call was not run."
                        ),
                        hint="Answer with what you have gathered so far.",
                    ),
                    summary="budget exhausted",
                ),
                0,
            )
            for _ in calls[allowed:]
        )
        records: list[ToolCallRecord] = []
        for call, (result, duration_ms) in zip(calls, results, strict=True):
            sink.emit(
                ToolFinished(
                    seq=0,
                    turn_id=turn_id,
                    call_id=call.call_id,
                    name=call.name,
                    summary=result.summary,
                    is_error=result.error is not None,
                    duration_ms=duration_ms,
                )
            )
            finished.add(call.call_id)
            ledger.add(result.evidence)
            content: dict[str, object] = (
                result.content if result.error is None else {"error": result.error.model_dump()}
            )
            builder.append_tool(call.call_id, call.name, json.dumps(content, default=str))
            try:
                arguments = json.loads(call.arguments_json)
            except json.JSONDecodeError:
                arguments = {}
            if not isinstance(arguments, dict):
                arguments = {}
            records.append(
                ToolCallRecord(
                    call_id=call.call_id,
                    tool_name=call.name,
                    arguments=arguments,
                    result=content,
                    evidence=list(result.evidence),
                    is_error=result.error is not None,
                    label=registry.describe(call.name, call.arguments_json),
                    summary=result.summary,
                    duration_ms=duration_ms,
                )
            )
            out_records.append(records[-1])
        return records
    except BaseException:
        for call in calls:
            if call.call_id not in finished:
                sink.emit(
                    ToolFinished(
                        seq=0,
                        turn_id=turn_id,
                        call_id=call.call_id,
                        name=call.name,
                        summary="failed",
                        is_error=True,
                        duration_ms=0,
                    )
                )
        raise


async def _run_tool_group(
    registry: ToolRegistry,
    ctx: ToolContext,
    to_run: list[ChatToolCall],
    cancel_event: asyncio.Event,
) -> list[tuple[ToolResult, int]]:
    """Run the calls concurrently in a task group (one failing tool cancels its siblings), raced
    against the cancel event; raises ``_Cancelled`` when the turn is stopped mid-tools."""

    async def _run(call: ChatToolCall) -> tuple[ToolResult, int]:
        started = monotonic()
        result = await registry.execute(ctx, call.name, call.arguments_json)
        return result, int((monotonic() - started) * 1000)

    if not to_run:
        return []

    async def _group() -> list[tuple[ToolResult, int]]:
        async with asyncio.TaskGroup() as tg:
            tasks = [tg.create_task(_run(call)) for call in to_run]
        return [task.result() for task in tasks]

    group_task = asyncio.create_task(_group())
    stopper = asyncio.create_task(cancel_event.wait())
    await asyncio.wait({group_task, stopper}, return_when=asyncio.FIRST_COMPLETED)
    if group_task.done():
        stopper.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await stopper
        return group_task.result()
    group_task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await group_task
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await stopper
    raise _Cancelled


async def run_turn(
    *,
    sessionmaker: async_sessionmaker[AsyncSession],
    llm: ChatLlmClient,
    registry: ToolRegistry,
    store: ChatStore,
    prompts: PromptRepo,
    conversation: ConversationRecord,
    user_id: UUID,
    content: str,
    turn_id: UUID,
    sink: FrameSink,
    cancel_event: asyncio.Event,
) -> None:
    """Run one turn to its end, emitting frames on ``sink`` and persisting through ``store``.
    Expected failures (the model's, cancellation, stop) are handled here; anything unexpected
    ends the turn as ``failed`` with the partial answer and the counters kept."""
    started = monotonic()
    budget = chat_contract.BUDGETS[conversation.scope]
    deadline = started + budget.max_turn_seconds
    scope_paper_id = conversation.paper_id if conversation.scope is ChatScope.PAPER else None

    template, paper = await load_chat_template(
        prompts, sessionmaker, scope=conversation.scope, paper_id=scope_paper_id
    )
    system_text, user_text, prompt_ver = render_chat_messages(
        template, scope=conversation.scope, paper=paper, content=content
    )
    transcript = await store.transcript(conversation.id, before_turn=turn_id)
    ledger = Ledger.from_transcript(transcript)
    tools = registry.chat_tools(ToolSurface.CHAT)
    builder = ContextBuilder(
        ChatTurnMessage(role="system", content=system_text),
        tool_schemas_json="".join(tool.model_dump_json() for tool in tools),
    )
    for turn in transcript:
        builder.add_history_turn(turn)
    builder.set_user_message(user_text)

    async def propose(paper_id: UUID, mode: ProposalMode, text: str) -> UUID:
        record = await store.create_proposal(
            turn_id=turn_id, user_id=user_id, paper_id=paper_id, mode=mode, text=text
        )
        sink.emit(
            ProposalFrame(
                seq=0,
                turn_id=turn_id,
                proposal_id=record.id,
                paper_id=paper_id,
                mode=mode,
                text=text,
            )
        )
        return record.id

    ctx = ToolContext(
        user_id=user_id,
        scope=conversation.scope,
        scope_paper_id=scope_paper_id,
        sessionmaker=sessionmaker,
        llm=llm,
        surface=ToolSurface.CHAT,
        conversation_id=conversation.id,
        turn_id=turn_id,
        propose=propose,
    )

    answer = ""
    steps_done = 0
    tool_calls_done = 0
    cost = 0.0
    input_tokens = 0
    output_tokens = 0
    model: str | None = None
    status: TurnStatus | None = None
    failure_message = FAILED_MESSAGE
    final_call = False
    final_call_made = False
    timed_out = False
    citations: dict[str, CitationRecord] = {}

    try:
        while status is None:
            if cancel_event.is_set() or await store.cancel_requested(turn_id):
                status = TurnStatus.CANCELLED
                break
            if final_call_made:
                # the final call was interrupted (deadline): end with what was gathered
                status = TurnStatus.BUDGET_EXHAUSTED
                break
            remaining = budget.max_steps - steps_done
            tool_hit = tool_calls_done >= budget.max_tool_calls
            cost_hit = cost >= budget.max_cost_usd
            time_hit = timed_out or monotonic() >= deadline
            # the final no-tools call is included in max_steps: the last step is reserved for it
            final_call = remaining <= 1 or tool_hit or cost_hit or time_hit
            if final_call:
                final_call_made = True
            steps_done += 1
            messages, still_over = builder.compact_current(budget)
            if still_over:
                # the input ceiling cannot be met even compacted: wrap the answer up now
                final_call = True
                final_call_made = True
            if final_call:
                messages = [
                    messages[0].model_copy(
                        update={"content": messages[0].content + "\n\n" + BUDGET_EXHAUSTED_HINT}
                    ),
                    *messages[1:],
                ]
            step_text = ""  # with the blank-line separator (frames and answer)
            step_raw = ""  # as the model produced it (the step record)
            calls: list[ChatToolCall] = []
            step_usage: LlmUsage | None = None  # the step's accounted usage (sum of on_usage)
            stream_end_usage: LlmUsage | None = None
            step_interrupted: str | None = None  # "cut" (wall-clock budget) or "cancelled" (Stop)
            step_deadline = monotonic() + FINAL_CALL_TIMEOUT_S if final_call else deadline
            step_usages: list[LlmUsage] = []
            step_open = [True]  # closed once the step's usage is accounted

            def _on_usage(
                usage: LlmUsage,
                estimated: bool,
                _box: list[LlmUsage] = step_usages,
                _open: list[bool] = step_open,
            ) -> None:
                # The contract: on_usage fires before the iteration ends, before an exception
                # reaches us, or before aclose() returns. It only appends to the step's list here;
                # the step is accounted once, at its end. A report after that is logged and ignored.
                if not _open[0]:
                    logger.warning(
                        "chat turn %s: on_usage reported after the step ended; ignored", turn_id
                    )
                    return
                _box.append(usage)

            stream = llm.stream_chat(
                task=LlmTask.CHAT,
                messages=messages,
                tools=tools,
                tool_choice="none" if final_call else "auto",
                paper_id=scope_paper_id,
                on_usage=_on_usage,
            )
            try:
                async for event in _events(stream, cancel_event, step_deadline):
                    if isinstance(event, TextDelta):
                        piece = ("\n\n" if (answer and not step_text) else "") + event.text
                        step_text += piece
                        step_raw += event.text
                        answer += piece
                        sink.emit(TextDeltaFrame(seq=0, turn_id=turn_id, text=piece))
                    elif isinstance(event, ToolCallRequest):
                        calls.append(event.call)
                    elif isinstance(event, StreamEnd):
                        stream_end_usage = event.usage
            except (LlmUnavailable, LlmError):
                logger.warning("chat turn %s: the model failed", turn_id, exc_info=True)
                status = TurnStatus.FAILED
            except _StreamDeadline:
                timed_out = True
                step_interrupted = "cut"
            except _Cancelled:
                step_interrupted = "cancelled"
            finally:
                await _aclose_stream(stream)
            # account the step's usage exactly once, at its end: the sum of what on_usage
            # reported (a retried call reports once per recorded attempt), or StreamEnd's usage
            # when the client never calls on_usage
            if step_usages:
                step_usage = _sum_usages(step_usages)
            elif stream_end_usage is not None:
                step_usage = stream_end_usage
            step_open[0] = False  # the step is closed: a late on_usage is logged and ignored
            if step_usage is not None:
                cost += step_usage.cost_usd or 0.0
                input_tokens += step_usage.input_tokens
                output_tokens += step_usage.output_tokens
                if model is None:
                    model = step_usage.model
            if status is not None:
                if status is TurnStatus.FAILED and (step_raw or calls or step_usage is not None):
                    # record the failed step (partial text, its calls never ran, its usage)
                    await store.record_step(
                        turn_id=turn_id,
                        step=StepRecord(
                            step=steps_done,
                            text=step_raw,
                            tool_calls=[_interrupted_record(registry, call) for call in calls],
                            input_tokens=step_usage.input_tokens if step_usage else 0,
                            output_tokens=step_usage.output_tokens if step_usage else 0,
                            cost_usd=(step_usage.cost_usd or 0.0) if step_usage else 0.0,
                        ),
                    )
                    await store.save_partial(turn_id=turn_id, content_md=answer)
                break
            if step_interrupted is not None:
                # record the interrupted step (with its partial usage): the calls it collected
                # never ran, so they get "cancelled" error records and no step number skips
                await store.record_step(
                    turn_id=turn_id,
                    step=StepRecord(
                        step=steps_done,
                        text=step_raw,
                        tool_calls=[_interrupted_record(registry, call) for call in calls],
                        input_tokens=step_usage.input_tokens if step_usage else 0,
                        output_tokens=step_usage.output_tokens if step_usage else 0,
                        cost_usd=(step_usage.cost_usd or 0.0) if step_usage else 0.0,
                    ),
                )
                await store.save_partial(turn_id=turn_id, content_md=answer)
                if step_interrupted == "cancelled":
                    raise _Cancelled
                # cut by the wall-clock budget: when the step had already streamed text, end now
                # with the partial answer (a final call would end on an assistant message, which
                # providers reject); only a text-less cut step gets the final no-tools call
                if step_text:
                    status = TurnStatus.BUDGET_EXHAUSTED
                    break
                continue
            builder.append_assistant(step_text, tuple(calls))
            step_input = step_usage.input_tokens if step_usage is not None else 0
            step_output = step_usage.output_tokens if step_usage is not None else 0
            step_cost = (step_usage.cost_usd or 0.0) if step_usage is not None else 0.0
            if not calls or final_call:
                await store.record_step(
                    turn_id=turn_id,
                    step=StepRecord(
                        step=steps_done,
                        text=step_raw,
                        input_tokens=step_input,
                        output_tokens=step_output,
                        cost_usd=step_cost,
                    ),
                )
                await store.save_partial(turn_id=turn_id, content_md=answer)
                status = TurnStatus.BUDGET_EXHAUSTED if final_call else TurnStatus.COMPLETED
                break
            allowed = max(0, budget.max_tool_calls - tool_calls_done)
            records_acc: list[ToolCallRecord] = []
            try:
                records = await _execute_tool_calls(
                    registry=registry,
                    ctx=ctx,
                    sink=sink,
                    ledger=ledger,
                    builder=builder,
                    turn_id=turn_id,
                    calls=calls,
                    allowed=allowed,
                    max_tool_calls=budget.max_tool_calls,
                    cancel_event=cancel_event,
                    out_records=records_acc,
                )
            except _Cancelled:
                # Stop during the tools: record the step with the finished results plus
                # "cancelled" error records for the unfinished calls, then end cancelled
                done_ids = {record.call_id for record in records_acc}
                records = records_acc + [
                    _interrupted_record(registry, call)
                    for call in calls
                    if call.call_id not in done_ids
                ]
                tool_calls_done += len(records_acc)
                await store.record_step(
                    turn_id=turn_id,
                    step=StepRecord(
                        step=steps_done,
                        text=step_raw,
                        tool_calls=records,
                        input_tokens=step_input,
                        output_tokens=step_output,
                        cost_usd=step_cost,
                    ),
                )
                await store.save_partial(turn_id=turn_id, content_md=answer)
                raise
            tool_calls_done += min(len(calls), allowed)  # executed calls only
            await store.record_step(
                turn_id=turn_id,
                step=StepRecord(
                    step=steps_done,
                    text=step_raw,
                    tool_calls=records,
                    input_tokens=step_input,
                    output_tokens=step_output,
                    cost_usd=step_cost,
                ),
            )
            await store.save_partial(turn_id=turn_id, content_md=answer)
        assert status is not None
        await store.save_partial(turn_id=turn_id, content_md=answer)
    except _Cancelled:
        status = TurnStatus.CANCELLED
    except Exception:
        logger.exception("chat turn %s: unexpected failure", turn_id)
        if status is not TurnStatus.CANCELLED:
            status = TurnStatus.FAILED
            failure_message = GENERIC_FAILED_MESSAGE

    if status is TurnStatus.BUDGET_EXHAUSTED:
        piece = ("\n\n" if answer else "") + CUT_SHORT_NOTE
        answer += piece
        sink.emit(TextDeltaFrame(seq=0, turn_id=turn_id, text=piece))
        await store.save_partial(turn_id=turn_id, content_md=answer)

    # the citation check runs for every status (a cancelled partial answer is checked too),
    # with its own failure fallback of an empty map
    try:
        citations = await check_citations(answer, ledger, sessionmaker)
    except Exception:
        logger.exception("chat turn %s: the citation check failed", turn_id)
        citations = {}

    outcome = TurnOutcome(
        status=status,
        content_md=answer,
        citations=citations,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost,
        model=model,
        prompt_version=prompt_ver,
        steps=steps_done,
        tool_calls=tool_calls_done,
    )
    if status is TurnStatus.FAILED:
        await store.finish_turn(turn_id=turn_id, outcome=outcome)
        sink.emit(TurnErrorFrame(seq=0, turn_id=turn_id, message=failure_message))
        sink.emit(
            TurnDone(
                seq=0,
                turn_id=turn_id,
                status=status,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cost_usd=cost,
                steps=steps_done,
                tool_calls=tool_calls_done,
            )
        )
        return
    sink.emit(CitationsFrame(seq=0, turn_id=turn_id, citations=citations))
    await store.finish_turn(turn_id=turn_id, outcome=outcome)
    sink.emit(
        TurnDone(
            seq=0,
            turn_id=turn_id,
            status=status,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            steps=steps_done,
            tool_calls=tool_calls_done,
        )
    )
