"""In-memory implementations of the contracts, for tests and for tasks whose dependencies have
not merged yet. Not for production use."""

import hashlib
import math
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from pydantic import BaseModel

from paperz.contracts.blobstore import BlobNotFound, StoredBlob, content_key, sha256_hex
from paperz.contracts.domain import LlmTask, QueueItemKind, SourceName
from paperz.contracts.events import Event
from paperz.contracts.llm import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_LLM_MODEL,
    EMBEDDING_DIM,
    EmbeddingResult,
    LlmError,
    LlmMessage,
    LlmResult,
    LlmUnavailable,
    LlmUsage,
    PromptTemplate,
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
    depth: int
    exploration_run_id: UUID | None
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
        depth: int,
        exploration_run_id: UUID | None,
        enqueued_by: UUID | None,
        start_step: StepName | None = None,
    ) -> UUID:
        existing = self.items.get(paper_id)
        if existing is not None:
            existing.priority = max(existing.priority, priority)
            existing.depth = min(existing.depth, depth)
            return existing.item_id
        call = EnqueueCall(
            paper_id, kind, priority, depth, exploration_run_id, enqueued_by, start_step
        )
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


# --- Sprint 2: parsing and LLM fakes ----------------------------------------------------------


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
    """In-memory ``LlmClient``. Register a responder per task: either a fixed output model
    instance or a callable ``(messages, output_model) -> output``. Every call is recorded in
    ``calls``; ``unavailable`` > 0 makes the next calls raise ``LlmUnavailable``. Usage is
    approximated (4 characters per token, ``cost_per_call`` USD per call)."""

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
