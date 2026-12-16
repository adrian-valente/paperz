"""In-memory implementations of the contracts, for tests and for tasks whose dependencies have
not merged yet. Not for production use."""

import asyncio
import hashlib
import json
import math
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ValidationError

from paperz.contracts.blobstore import BlobNotFound, StoredBlob, content_key, sha256_hex
from paperz.contracts.chat import (
    CONVERSATION_TITLE_MAX_CHARS,
    TOOL_RESULT_MAX_CHARS,
    ChatEvent,
    ChatScope,
    CitationsFrame,
    ConversationRecord,
    ProposalMode,
    ProposalRecord,
    ProposalStatus,
    StepRecord,
    TextDeltaFrame,
    ToolContext,
    ToolError,
    ToolResult,
    ToolSpec,
    ToolSurface,
    TranscriptTurn,
    TurnDone,
    TurnOutcome,
    TurnStart,
    TurnStarted,
    TurnStatus,
)
from paperz.contracts.domain import LlmTask, QueueItemKind, SourceName
from paperz.contracts.events import Event
from paperz.contracts.llm import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_LLM_MODEL,
    EMBEDDING_DIM,
    ChatStreamEvent,
    ChatTool,
    ChatTurnMessage,
    EmbeddingResult,
    LlmError,
    LlmMessage,
    LlmResult,
    LlmUnavailable,
    LlmUsage,
    PromptTemplate,
    StreamEnd,
    TextDelta,
    ToolCallRequest,
)
from paperz.contracts.parsing import GrobidRejected, GrobidResult, GrobidUnavailable
from paperz.contracts.pipeline import StepName
from paperz.contracts.repos import CachedResponse
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    PdfCandidate,
    SourcePaper,
    SourceRef,
)

Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


class InMemoryCacheRepo:
    def __init__(self, clock: Clock = utcnow) -> None:
        self._clock = clock
        self._data: dict[str, tuple[CachedResponse, datetime]] = {}

    async def get(self, key: str) -> CachedResponse | None:
        entry = self._data.get(key)
        if entry is None or entry[1] <= self._clock():
            return None
        return entry[0]

    async def set(self, key: str, response: CachedResponse, ttl_s: float) -> None:
        self._data[key] = (response, self._clock() + timedelta(seconds=ttl_s))


class InMemoryRateLimitRepo:
    """Token bucket per source; single-process only."""

    def __init__(self, clock: Clock = utcnow) -> None:
        self._clock = clock
        self._buckets: dict[SourceName, tuple[float, datetime]] = {}

    async def acquire(self, source: SourceName, rate_per_s: float, burst: int) -> float:
        now = self._clock()
        tokens, updated = self._buckets.get(source, (float(burst), now))
        tokens = min(float(burst), tokens + (now - updated).total_seconds() * rate_per_s)
        if tokens >= 1.0:
            self._buckets[source] = (tokens - 1.0, now)
            return 0.0
        self._buckets[source] = (tokens, now)
        return (1.0 - tokens) / rate_per_s


class InMemoryCircuitBreakerRepo:
    def __init__(self, clock: Clock = utcnow) -> None:
        self._clock = clock
        self._failures: dict[SourceName, int] = {}
        self._open_until: dict[SourceName, datetime] = {}

    async def record_failure(self, source: SourceName) -> int:
        self._failures[source] = self._failures.get(source, 0) + 1
        return self._failures[source]

    async def record_success(self, source: SourceName) -> None:
        self._failures[source] = 0
        self._open_until.pop(source, None)

    async def open_until(self, source: SourceName) -> datetime | None:
        until = self._open_until.get(source)
        if until is not None and until <= self._clock():
            del self._open_until[source]
            return None
        return until

    async def trip(self, source: SourceName, until: datetime) -> None:
        self._open_until[source] = until


class InMemoryBlobStore:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    async def put(self, data: bytes, *, namespace: str, ext: str) -> StoredBlob:
        sha = sha256_hex(data)
        key = content_key(namespace, sha, ext)
        self.blobs.setdefault(key, data)
        return StoredBlob(key=key, sha256=sha, size=len(data))

    async def get(self, key: str) -> bytes:
        try:
            return self.blobs[key]
        except KeyError:
            raise BlobNotFound(key) from None

    async def stream(self, key: str, chunk_size: int = 1 << 16) -> AsyncIterator[bytes]:
        data = await self.get(key)
        for start in range(0, len(data), chunk_size):
            yield data[start : start + chunk_size]

    async def exists(self, key: str) -> bool:
        return key in self.blobs

    async def delete(self, key: str) -> None:
        self.blobs.pop(key, None)


class FakeSourceClient:
    """Serves canned ``SourcePaper`` records. Register a paper under each of its identifiers."""

    def __init__(self, name: SourceName, papers: list[SourcePaper] | None = None) -> None:
        self.name = name
        self.calls: list[tuple[str, Identifier]] = []
        self._papers: dict[Identifier, SourcePaper] = {}
        for paper in papers or []:
            self.add(paper)

    def add(self, paper: SourcePaper) -> None:
        for identifier in paper.ids.identifiers():
            self._papers[identifier] = paper

    def supports(self, identifier: Identifier) -> bool:
        return True

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self.calls.append(("get_paper", identifier))
        return self._papers.get(identifier)

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        return [await self.get_paper(identifier) for identifier in identifiers]

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        self.calls.append(("get_references", identifier))
        paper = self._papers.get(identifier)
        return None if paper is None else paper.references


class FakeTitleMatchSourceClient(FakeSourceClient):
    """A ``FakeSourceClient`` that also implements ``TitleMatchSource``: ``search_match`` returns
    the canned paper whose title equals the query after case/whitespace/punctuation folding, or
    the paper registered for that exact query with ``add_match``. Separate from
    ``FakeSourceClient`` so tests that never expected title searches keep their behaviour."""

    def __init__(self, name: SourceName, papers: list[SourcePaper] | None = None) -> None:
        super().__init__(name, papers)
        self.queries: list[str] = []
        self._matches: dict[str, SourcePaper | None] = {}

    @staticmethod
    def _fold(text: str) -> str:
        return " ".join("".join(c if c.isalnum() else " " for c in text.casefold()).split())

    def add_match(self, query: str, paper: SourcePaper | None) -> None:
        """Answer ``query`` with ``paper`` (or with "no match" for ``None``)."""
        self._matches[self._fold(query)] = paper

    async def search_match(self, query: str) -> SourcePaper | None:
        self.queries.append(query)
        folded = self._fold(query)
        if folded in self._matches:
            return self._matches[folded]
        for paper in self._papers.values():
            if paper.title is not None and self._fold(paper.title) == folded:
                return paper
        return None


class FakePdfCandidateProvider:
    def __init__(self, candidates: dict[str, list[PdfCandidate]] | None = None) -> None:
        """``candidates`` maps any identifier string (``str(Identifier)``) to its candidates."""
        self._candidates = candidates or {}

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        for identifier in ids.identifiers():
            if str(identifier) in self._candidates:
                return self._candidates[str(identifier)]
        return []


@dataclass
class EnqueueCall:
    paper_id: UUID
    kind: QueueItemKind
    priority: int
    enqueued_by: UUID | None
    start_step: StepName | None
    item_id: UUID = field(default_factory=uuid.uuid4)


class RecordingEnqueuer:
    """Records enqueue calls and applies the dedup rule (one live item per paper)."""

    def __init__(self) -> None:
        self.items: dict[UUID, EnqueueCall] = {}

    async def __call__(
        self,
        *,
        paper_id: UUID,
        kind: QueueItemKind,
        priority: int,
        enqueued_by: UUID | None,
        start_step: StepName | None = None,
    ) -> UUID:
        existing = self.items.get(paper_id)
        if existing is not None:
            existing.priority = max(existing.priority, priority)
            return existing.item_id
        call = EnqueueCall(paper_id, kind, priority, enqueued_by, start_step)
        self.items[paper_id] = call
        return call.item_id


class RecordingPublisher:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, event: Event) -> None:
        self.events.append(event)


def make_source_paper(
    source: SourceName = SourceName.S2,
    *,
    doi: str | None = None,
    arxiv_id: str | None = None,
    s2_id: str | None = None,
    title: str = "A test paper",
    year: int | None = 2024,
    references: list[SourceRef] | None = None,
) -> SourcePaper:
    """Small factory for tests."""
    return SourcePaper(
        source=source,
        ids=ExternalIds(doi=doi, arxiv_id=arxiv_id, s2_id=s2_id),
        title=title,
        year=year,
        references=references,
    )


# --- Parsing and LLM fakes -----------------------------------------------------------------------


class FakeGrobidClient:
    """Returns canned TEI per PDF sha256 (or ``default_tei``). ``unavailable`` > 0 makes the next
    calls raise ``GrobidUnavailable``; ``rejected`` holds sha256s that raise ``GrobidRejected``."""

    def __init__(
        self,
        tei_by_sha256: dict[str, str] | None = None,
        *,
        default_tei: str | None = None,
        grobid_version: str = "0.9.1",
    ) -> None:
        self.tei_by_sha256 = tei_by_sha256 or {}
        self.default_tei = default_tei
        self.grobid_version = grobid_version
        self.unavailable = 0
        self.rejected: set[str] = set()
        self.calls: list[str] = []

    async def process_fulltext(self, pdf: bytes) -> GrobidResult:
        sha = sha256_hex(pdf)
        self.calls.append(sha)
        if self.unavailable > 0:
            self.unavailable -= 1
            raise GrobidUnavailable(30.0)
        if sha in self.rejected:
            raise GrobidRejected(f"cannot parse PDF {sha[:12]}")
        tei = self.tei_by_sha256.get(sha, self.default_tei)
        if tei is None:
            raise GrobidRejected(f"no canned TEI for PDF {sha[:12]}")
        return GrobidResult(tei=tei, grobid_version=self.grobid_version)


LlmResponder = Callable[[Sequence[LlmMessage], type[BaseModel]], BaseModel]


@dataclass
class LlmCall:
    task: LlmTask
    messages: list[LlmMessage]
    output_model: type[BaseModel]
    prompt_version: str
    paper_id: UUID | None
    label_id: UUID | None = None


@dataclass
class ChatCall:
    """One ``FakeLlmClient.stream_chat`` call."""

    task: LlmTask
    messages: list[ChatTurnMessage]
    tools: list[ChatTool]
    tool_choice: str
    paper_id: UUID | None


ChatScriptItem = ChatStreamEvent | BaseException | float
"""A scripted chat step item: an event to yield, an exception to raise at that point, or a pause
in seconds (``asyncio.sleep``, for cancellation tests)."""


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def fake_embedding(text: str) -> list[float]:
    """Deterministic unit vector of length ``EMBEDDING_DIM`` derived from ``text``."""
    values: list[float] = []
    counter = 0
    while len(values) < EMBEDDING_DIM:
        digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
        values.extend((byte - 127.5) / 127.5 for byte in digest)
        counter += 1
    vector = values[:EMBEDDING_DIM]
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class FakeLlmClient:
    """In-memory ``LlmClient`` and ``ChatLlmClient``. Register a responder per task: either a
    fixed output model instance or a callable ``(messages, output_model) -> output``. Every call
    is recorded in ``calls``; ``unavailable`` > 0 makes the next calls raise ``LlmUnavailable``.
    Usage is approximated (4 characters per token, ``cost_per_call`` USD per call).

    Chat: ``script_chat(step1, step2, …)`` queues one list of :data:`ChatScriptItem` per
    ``stream_chat`` call (one model step). A step without a ``StreamEnd`` gets one appended
    (``finish_reason`` ``tool_calls`` when it requested tools, else ``stop``). Calls are recorded
    in ``chat_calls``; an unscripted call raises ``LlmError``."""

    def __init__(
        self,
        responders: dict[LlmTask, BaseModel | LlmResponder] | None = None,
        *,
        model: str = DEFAULT_LLM_MODEL,
        cost_per_call: float = 0.001,
    ) -> None:
        self.responders: dict[LlmTask, BaseModel | LlmResponder] = dict(responders or {})
        self.model = model
        self.cost_per_call = cost_per_call
        self.unavailable = 0
        self.calls: list[LlmCall] = []
        self.embedded: list[str] = []
        self.chat_script: list[list[ChatScriptItem]] = []
        self.chat_calls: list[ChatCall] = []

    def script_chat(self, *steps: Sequence[ChatScriptItem]) -> None:
        self.chat_script.extend(list(step) for step in steps)

    async def stream_chat(
        self,
        *,
        task: LlmTask,
        messages: Sequence[ChatTurnMessage],
        tools: Sequence[ChatTool],
        tool_choice: Literal["auto", "none"] = "auto",
        paper_id: UUID | None = None,
        on_usage: Callable[[LlmUsage, bool], None] | None = None,
    ) -> AsyncIterator[ChatStreamEvent]:
        """Scripted streaming (see :meth:`script_chat`). ``on_usage`` is called exactly once per
        call: before yielding the ``StreamEnd`` (scripted or auto-appended) with its usage when
        the script completes - like the real client, so a Stop in the same tick as StreamEnd
        still reports the scripted usage - and with a deterministic partial usage when the
        consumer closes early or the script raises, whenever the scripted step has started:
        input tokens from the request messages (4 chars/token, as below), output tokens from
        the events already yielded, cost ``cost_per_call`` (a call bills as a whole),
        ``estimated=True``.
        """
        self.chat_calls.append(ChatCall(task, list(messages), list(tools), tool_choice, paper_id))
        if self.unavailable > 0:
            self.unavailable -= 1
            raise LlmUnavailable(60.0)
        if not self.chat_script:
            raise LlmError("FakeLlmClient: no scripted chat step left")
        step = self.chat_script.pop(0)
        step_started = True  # the call "got a response": a partial is reported on close/failure
        input_chars = sum(len(m.content) for m in messages)
        ended = False
        asked_tools = False
        output_chars = 0
        reported = False

        def _report(usage: LlmUsage, estimated: bool) -> None:
            nonlocal reported
            if on_usage is not None and not reported:
                reported = True
                on_usage(usage, estimated)

        try:
            for item in step:
                if isinstance(item, BaseException):
                    raise item
                if isinstance(item, int | float):
                    await asyncio.sleep(item)
                    continue
                if isinstance(item, StreamEnd):
                    ended = True
                    # report before yielding StreamEnd, like the real client (a Stop in the
                    # same tick as StreamEnd must still report the scripted usage)
                    _report(item.usage, item.usage_estimated)
                    yield item
                    continue
                if isinstance(item, ToolCallRequest):
                    asked_tools = True
                    output_chars += len(item.call.arguments_json)
                elif isinstance(item, TextDelta):
                    output_chars += len(item.text)
                yield item
            if not ended:
                end_usage = LlmUsage(
                    model=self.model,
                    input_tokens=max(1, input_chars // 4),
                    output_tokens=max(1, output_chars // 4),
                    cost_usd=self.cost_per_call,
                )
                _report(end_usage, False)
                yield StreamEnd(
                    finish_reason="tool_calls" if asked_tools else "stop",
                    usage=end_usage,
                )
        finally:
            # Early close (aclose/GeneratorExit) or a failure: report the partial usage of what
            # was produced whenever the scripted step has started, like the real client's finally
            # (which records the input tokens once a response arrived).
            if step_started and not reported:
                _report(
                    LlmUsage(
                        model=self.model,
                        input_tokens=max(1, input_chars // 4),
                        output_tokens=max(1, output_chars // 4),
                        cost_usd=self.cost_per_call,
                    ),
                    True,
                )

    async def complete_structured[OutputT: BaseModel](
        self,
        *,
        task: LlmTask,
        messages: Sequence[LlmMessage],
        output_model: type[OutputT],
        prompt_version: str,
        paper_id: UUID | None = None,
        label_id: UUID | None = None,
    ) -> LlmResult[OutputT]:
        self.calls.append(
            LlmCall(task, list(messages), output_model, prompt_version, paper_id, label_id)
        )
        if self.unavailable > 0:
            self.unavailable -= 1
            raise LlmUnavailable(60.0)
        responder = self.responders.get(task)
        if responder is None:
            raise LlmError(f"FakeLlmClient: no responder registered for task {task}")
        raw = responder if isinstance(responder, BaseModel) else responder(messages, output_model)
        output = output_model.model_validate(raw.model_dump())
        usage = LlmUsage(
            model=self.model,
            input_tokens=sum(_approx_tokens(m["content"]) for m in messages),
            output_tokens=_approx_tokens(output.model_dump_json()),
            cost_usd=self.cost_per_call,
        )
        return LlmResult(output=output, usage=usage)

    async def embed(self, texts: Sequence[str], *, paper_id: UUID | None = None) -> EmbeddingResult:
        if self.unavailable > 0:
            self.unavailable -= 1
            raise LlmUnavailable(60.0)
        self.embedded.extend(texts)
        usage = LlmUsage(
            model=DEFAULT_EMBED_MODEL,
            input_tokens=sum(_approx_tokens(t) for t in texts),
            output_tokens=0,
            cost_usd=0.0,
        )
        return EmbeddingResult(vectors=[fake_embedding(t) for t in texts], usage=usage)


class InMemoryPromptRepo:
    def __init__(self, templates: list[PromptTemplate] | None = None) -> None:
        self.templates: dict[LlmTask, PromptTemplate] = {t.task: t for t in templates or []}

    async def active(self, task: LlmTask) -> PromptTemplate:
        try:
            return self.templates[task]
        except KeyError:
            raise LookupError(f"no active prompt template for task {task}") from None


class InMemoryLlmCacheRepo:
    def __init__(self) -> None:
        self.entries: dict[str, tuple[dict[str, object], LlmUsage]] = {}

    async def get(self, key: str) -> dict[str, object] | None:
        entry = self.entries.get(key)
        return None if entry is None else entry[0]

    async def set(self, key: str, output: dict[str, object], usage: LlmUsage) -> None:
        self.entries[key] = (output, usage)


@dataclass
class UsageRecord:
    task: LlmTask
    usage: LlmUsage
    paper_id: UUID | None
    label_id: UUID | None = None


class RecordingUsageRecorder:
    def __init__(self) -> None:
        self.records: list[UsageRecord] = []

    async def record(
        self,
        *,
        task: LlmTask,
        usage: LlmUsage,
        paper_id: UUID | None = None,
        label_id: UUID | None = None,
    ) -> None:
        self.records.append(UsageRecord(task, usage, paper_id, label_id))


# --- chat (sprint 7) -----------------------------------------------------------------------------


def conversation_title(content: str) -> str:
    """The title of a conversation: its first user message, on one line, truncated."""
    line = " ".join(content.split())
    if len(line) <= CONVERSATION_TITLE_MAX_CHARS:
        return line
    return line[: CONVERSATION_TITLE_MAX_CHARS - 1].rstrip() + "…"


@dataclass
class _FakeTurn:
    turn_id: UUID
    conversation_id: UUID
    user_id: UUID
    client_message_id: str
    user_message_id: UUID
    assistant_message_id: UUID
    user_content: str
    status: TurnStatus = TurnStatus.RUNNING
    content_md: str = ""
    steps: list[StepRecord] = field(default_factory=list)
    outcome: TurnOutcome | None = None
    cancel_requested: bool = False


class InMemoryChatStore:
    """In-memory ``ChatStore`` (same ownership, idempotency and title rules as the real one)."""

    def __init__(self, clock: Clock = utcnow) -> None:
        self.clock = clock
        self.conversations: dict[UUID, ConversationRecord] = {}
        self.turns: dict[UUID, _FakeTurn] = {}
        self.proposals: dict[UUID, ProposalRecord] = {}

    async def create_conversation(
        self, *, user_id: UUID, scope: ChatScope, paper_id: UUID | None
    ) -> ConversationRecord:
        now = self.clock()
        record = ConversationRecord(
            id=uuid.uuid4(),
            user_id=user_id,
            scope=scope,
            paper_id=paper_id,
            title="",
            created_at=now,
            updated_at=now,
        )
        self.conversations[record.id] = record
        return record

    async def get_conversation(
        self, conversation_id: UUID, *, user_id: UUID
    ) -> ConversationRecord | None:
        record = self.conversations.get(conversation_id)
        return record if record is not None and record.user_id == user_id else None

    async def begin_turn(
        self, *, conversation_id: UUID, user_id: UUID, content: str, client_message_id: str
    ) -> TurnStart:
        for turn in self.turns.values():
            if (
                turn.conversation_id == conversation_id
                and turn.client_message_id == client_message_id
            ):
                return TurnStart(
                    turn_id=turn.turn_id,
                    user_message_id=turn.user_message_id,
                    assistant_message_id=turn.assistant_message_id,
                    created=False,
                    status=turn.status,
                )
        turn = _FakeTurn(
            turn_id=uuid.uuid4(),
            conversation_id=conversation_id,
            user_id=user_id,
            client_message_id=client_message_id,
            user_message_id=uuid.uuid4(),
            assistant_message_id=uuid.uuid4(),
            user_content=content,
        )
        self.turns[turn.turn_id] = turn
        conversation = self.conversations[conversation_id]
        updates: dict[str, Any] = {"updated_at": self.clock()}
        if not conversation.title:
            updates["title"] = conversation_title(content)
        self.conversations[conversation_id] = conversation.model_copy(update=updates)
        return TurnStart(
            turn_id=turn.turn_id,
            user_message_id=turn.user_message_id,
            assistant_message_id=turn.assistant_message_id,
            created=True,
            status=turn.status,
        )

    async def transcript(
        self, conversation_id: UUID, *, before_turn: UUID | None = None
    ) -> list[TranscriptTurn]:
        out: list[TranscriptTurn] = []
        for turn in self.turns.values():
            if turn.conversation_id != conversation_id:
                continue
            if before_turn is not None and turn.turn_id == before_turn:
                break
            if turn.status is TurnStatus.RUNNING:
                continue
            out.append(
                TranscriptTurn(
                    turn_id=turn.turn_id,
                    user_content=turn.user_content,
                    assistant_content=turn.content_md,
                    status=turn.status,
                    steps=list(turn.steps),
                )
            )
        return out

    async def record_step(self, *, turn_id: UUID, step: StepRecord) -> None:
        turn = self.turns[turn_id]
        if turn.status is not TurnStatus.RUNNING:
            return  # the turn already finished: a late step is a no-op
        turn.steps.append(step)

    async def save_partial(self, *, turn_id: UUID, content_md: str) -> None:
        turn = self.turns[turn_id]
        if turn.status is not TurnStatus.RUNNING:
            return  # the turn already finished: a late partial is a no-op
        turn.content_md = content_md

    async def create_proposal(
        self, *, turn_id: UUID, user_id: UUID, paper_id: UUID, mode: ProposalMode, text: str
    ) -> ProposalRecord:
        turn = self.turns[turn_id]
        record = ProposalRecord(
            id=uuid.uuid4(),
            conversation_id=turn.conversation_id,
            turn_id=turn_id,
            user_id=user_id,
            paper_id=paper_id,
            mode=mode,
            text=text,
            status=ProposalStatus.PENDING,
            created_at=self.clock(),
        )
        self.proposals[record.id] = record
        return record

    async def finish_turn(self, *, turn_id: UUID, outcome: TurnOutcome) -> None:
        turn = self.turns[turn_id]
        if turn.status is not TurnStatus.RUNNING:
            return  # applies once: later calls are ignored
        turn.status = outcome.status
        turn.content_md = outcome.content_md
        turn.outcome = outcome
        conversation = self.conversations[turn.conversation_id]
        self.conversations[turn.conversation_id] = conversation.model_copy(
            update={
                "updated_at": self.clock(),
                "total_cost_usd": conversation.total_cost_usd + outcome.cost_usd,
            }
        )

    async def request_cancel(self, turn_id: UUID, *, user_id: UUID) -> bool:
        turn = self.turns.get(turn_id)
        if turn is None or turn.user_id != user_id or turn.status is not TurnStatus.RUNNING:
            return False
        turn.cancel_requested = True
        return True

    async def cancel_requested(self, turn_id: UUID) -> bool:
        turn = self.turns.get(turn_id)
        return turn is not None and turn.cancel_requested


class FakeToolRegistry:
    """In-memory ``ToolRegistry`` over the given specs: argument validation, the surface filter,
    a timeout and the size cap, with domain errors returned as data (like the real one)."""

    def __init__(self, specs: Sequence[ToolSpec[Any]] = (), *, timeout_s: float = 20.0) -> None:
        self._specs: dict[str, ToolSpec[Any]] = {spec.name: spec for spec in specs}
        self.timeout_s = timeout_s
        self.executed: list[tuple[str, str]] = []

    def specs(self, surface: ToolSurface) -> list[ToolSpec[Any]]:
        return [spec for spec in self._specs.values() if surface in spec.surfaces]

    def chat_tools(self, surface: ToolSurface) -> list[ChatTool]:
        return [
            ChatTool(
                name=spec.name,
                description=spec.description,
                parameters=spec.args_model.model_json_schema(),
            )
            for spec in self.specs(surface)
        ]

    def describe(self, name: str, arguments_json: str) -> str:
        spec = self._specs.get(name)
        if spec is None:
            return name
        try:
            return spec.describe(spec.args_model.model_validate_json(arguments_json))
        except ValidationError:
            return name

    async def execute(self, ctx: ToolContext, name: str, arguments_json: str) -> ToolResult:
        self.executed.append((name, arguments_json))
        spec = self._specs.get(name)
        if spec is None or ctx.surface not in spec.surfaces:
            return ToolResult(
                error=ToolError(code="unknown_tool", message=f"no tool named {name!r}"),
                summary="unknown tool",
            )
        try:
            args = spec.args_model.model_validate_json(arguments_json)
        except ValidationError as exc:
            return ToolResult(
                error=ToolError(
                    code="invalid_arguments",
                    message=str(exc.errors(include_url=False))[:500],
                    hint="Fix the arguments to match the tool's schema and call it again.",
                ),
                summary="invalid arguments",
            )
        try:
            result = await asyncio.wait_for(spec.handler(ctx, args), timeout=self.timeout_s)
        except TimeoutError:
            return ToolResult(
                error=ToolError(code="timeout", message=f"{name} took too long"),
                summary="timed out",
            )
        encoded = json.dumps(result.content, default=str)
        if len(encoded) > TOOL_RESULT_MAX_CHARS:
            return result.model_copy(
                update={
                    "content": {"truncated_json": encoded[:TOOL_RESULT_MAX_CHARS]},
                    "truncated": True,
                }
            )
        return result


@dataclass
class _FakeTurnHandle:
    turn_id: UUID
    frames: list[ChatEvent] = field(default_factory=list)
    done: bool = False
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def emit(self, frame: ChatEvent) -> None:
        self.frames.append(frame)
        if isinstance(frame, TurnDone):
            self.done = True
        self.changed.set()

    async def events(self, after_seq: int = 0) -> AsyncIterator[ChatEvent]:
        sent = after_seq
        while True:
            for frame in self.frames:
                if frame.seq > sent:
                    sent = frame.seq
                    yield frame
            if self.done:
                return
            self.changed.clear()
            await self.changed.wait()


class FakeChatHarness:
    """A scripted ``ChatHarness`` for API tests: each new turn answers ``reply`` word by word
    (``turn.started``, ``text.delta``…, ``citations``, ``turn.done``) and stores it through
    ``store``. With ``hold`` set, a turn stops after its first delta until ``hold`` is set or the
    turn is cancelled (for re-attach and Stop tests)."""

    def __init__(
        self,
        store: InMemoryChatStore | Any,
        *,
        reply: str = "A scripted answer.",
        cost_usd: float = 0.002,
        hold: asyncio.Event | None = None,
    ) -> None:
        self.store = store
        self.reply = reply
        self.cost_usd = cost_usd
        self.hold = hold
        self.handles: dict[UUID, _FakeTurnHandle] = {}
        self.tasks: dict[UUID, asyncio.Task[None]] = {}
        self.cancelled: set[UUID] = set()

    async def start_turn(
        self,
        *,
        conversation: ConversationRecord,
        user_id: UUID,
        content: str,
        client_message_id: str,
    ) -> _FakeTurnHandle:
        start = await self.store.begin_turn(
            conversation_id=conversation.id,
            user_id=user_id,
            content=content,
            client_message_id=client_message_id,
        )
        handle = self.handles.get(start.turn_id)
        if handle is not None:
            return handle
        handle = _FakeTurnHandle(turn_id=start.turn_id)
        self.handles[start.turn_id] = handle
        if not start.created:
            handle.emit(
                TurnDone(
                    seq=1,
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
        handle.emit(
            TurnStarted(
                seq=1,
                turn_id=start.turn_id,
                conversation_id=conversation.id,
                user_message_id=start.user_message_id,
                assistant_message_id=start.assistant_message_id,
            )
        )
        self.tasks[start.turn_id] = asyncio.create_task(self._run(handle))
        return handle

    async def _run(self, handle: _FakeTurnHandle) -> None:
        seq = 1
        text = ""
        words = self.reply.split(" ")
        for index, word in enumerate(words):
            piece = word if index == 0 else " " + word
            text += piece
            seq += 1
            handle.emit(TextDeltaFrame(seq=seq, turn_id=handle.turn_id, text=piece))
            if index == 0 and self.hold is not None:
                await self.hold.wait()
            if handle.turn_id in self.cancelled:
                break
        status = TurnStatus.CANCELLED if handle.turn_id in self.cancelled else TurnStatus.COMPLETED
        cost = self.cost_usd if status is TurnStatus.COMPLETED else 0.0
        await self.store.finish_turn(
            turn_id=handle.turn_id,
            outcome=TurnOutcome(status=status, content_md=text, cost_usd=cost, steps=1),
        )
        handle.emit(CitationsFrame(seq=seq + 1, turn_id=handle.turn_id, citations={}))
        handle.emit(
            TurnDone(
                seq=seq + 2,
                turn_id=handle.turn_id,
                status=status,
                input_tokens=0,
                output_tokens=0,
                cost_usd=cost,
                steps=1,
                tool_calls=0,
            )
        )

    def attach(self, turn_id: UUID) -> _FakeTurnHandle | None:
        return self.handles.get(turn_id)

    async def cancel(self, turn_id: UUID) -> None:
        self.cancelled.add(turn_id)
        if self.hold is not None:
            self.hold.set()
        task = self.tasks.get(turn_id)
        if task is not None:
            await task

    async def aclose(self) -> None:
        for turn_id in list(self.tasks):
            if not self.tasks[turn_id].done():
                await self.cancel(turn_id)
