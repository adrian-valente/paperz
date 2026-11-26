"""In-memory implementations of the contracts, for tests and for tasks whose dependencies have
not merged yet. Not for production use."""

import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from paperz.contracts.blobstore import BlobNotFound, StoredBlob, content_key, sha256_hex
from paperz.contracts.domain import QueueItemKind, SourceName
from paperz.contracts.events import Event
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
