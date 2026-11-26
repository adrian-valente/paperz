"""Contract sanity checks. The typed assignments make mypy verify that each fake satisfies its
protocol, so the fakes stay interchangeable with the real implementations."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from paperz.contracts.blobstore import BlobNotFound, BlobStore, content_key, sha256_hex
from paperz.contracts.domain import QueueItemKind, QueueItemState, SourceName
from paperz.contracts.events import (
    QueueItemChanged,
    SourcePaused,
    decode_event,
    encode_event,
)
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
    InMemoryCacheRepo,
    InMemoryCircuitBreakerRepo,
    InMemoryRateLimitRepo,
    RecordingEnqueuer,
    RecordingPublisher,
    make_source_paper,
)
from paperz.contracts.pipeline import (
    DEFAULT_START_STEP,
    PIPELINE_ORDER,
    STEP_PAPER_STATUS,
    Enqueuer,
    EventPublisher,
    Priority,
    StepName,
    StepResult,
)
from paperz.contracts.repos import CachedResponse, CacheRepo, CircuitBreakerRepo, RateLimitRepo
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    PdfCandidateProvider,
    SourceClient,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def test_fakes_satisfy_protocols() -> None:
    clock = FakeClock()
    client: SourceClient = FakeSourceClient(SourceName.S2)
    provider: PdfCandidateProvider = FakePdfCandidateProvider()
    store: BlobStore = InMemoryBlobStore()
    cache: CacheRepo = InMemoryCacheRepo(clock)
    limiter: RateLimitRepo = InMemoryRateLimitRepo(clock)
    breaker: CircuitBreakerRepo = InMemoryCircuitBreakerRepo(clock)
    enqueue: Enqueuer = RecordingEnqueuer()
    publish: EventPublisher = RecordingPublisher()
    assert all([client, provider, store, cache, limiter, breaker, enqueue, publish])


def test_external_ids_priority_order() -> None:
    ids = ExternalIds(pmid="123", doi="10.1/x", s2_id="abc", arxiv_id="2101.00001")
    assert [i.kind for i in ids.identifiers()] == [IdKind.DOI, IdKind.ARXIV, IdKind.S2, IdKind.PMID]
    assert ExternalIds().is_empty()


def test_identifier_is_hashable_and_printable() -> None:
    a = Identifier(kind=IdKind.DOI, value="10.1/x")
    assert {a: 1}[Identifier(kind=IdKind.DOI, value="10.1/x")] == 1
    assert str(a) == "doi:10.1/x"


def test_pipeline_tables_cover_every_step() -> None:
    assert set(PIPELINE_ORDER) == set(StepName) == set(STEP_PAPER_STATUS)
    assert set(DEFAULT_START_STEP) == set(QueueItemKind)
    assert DEFAULT_START_STEP[QueueItemKind.RESUME_AFTER_PDF] == StepName.PARSE


def test_priorities_match_design() -> None:
    assert Priority.USER_ADDED > Priority.RESUME_AFTER_PDF > Priority.MANUAL_REPROCESS
    assert Priority.MANUAL_REPROCESS > Priority.IMPORT > Priority.exploration(1)
    assert (Priority.exploration(1), Priority.exploration(2)) == (40, 30)


def test_step_result_constructors() -> None:
    assert StepResult.proceed().outcome == "continue"
    assert StepResult.park("needs_pdf") == StepResult("park", reason="needs_pdf")
    deferred = StepResult.defer(30, "s2 circuit open")
    assert (deferred.outcome, deferred.delay_s) == ("defer", 30)


def test_queue_terminal_states() -> None:
    terminal = {s for s in QueueItemState if s.is_terminal}
    assert terminal == {QueueItemState.DONE, QueueItemState.FAILED, QueueItemState.CANCELLED}


def test_event_roundtrip() -> None:
    event = QueueItemChanged(
        item_id=uuid.uuid4(), paper_id=uuid.uuid4(), state=QueueItemState.RUNNING, priority=100
    )
    decoded = decode_event(encode_event(event))
    assert decoded == event
    paused = decode_event(SourcePaused(source=SourceName.S2, until=None).model_dump_json())
    assert isinstance(paused, SourcePaused)


def test_event_payload_size_is_enforced() -> None:
    event = QueueItemChanged(
        item_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        state=QueueItemState.FAILED,
        priority=1,
        error="x" * 10_000,
    )
    with pytest.raises(ValueError, match="too large"):
        encode_event(event)


async def test_blobstore_is_content_addressed() -> None:
    store = InMemoryBlobStore()
    first = await store.put(b"%PDF-1.7 data", namespace="pdf", ext="pdf")
    second = await store.put(b"%PDF-1.7 data", namespace="pdf", ext="pdf")
    assert first == second
    sha = sha256_hex(b"%PDF-1.7 data")
    assert first.key == content_key("pdf", sha, "pdf") == f"pdf/{sha[:2]}/{sha[2:4]}/{sha}.pdf"
    assert b"".join([chunk async for chunk in store.stream(first.key, chunk_size=4)]) == (
        b"%PDF-1.7 data"
    )
    with pytest.raises(BlobNotFound):
        await store.get("pdf/missing")


async def test_cache_expires() -> None:
    clock = FakeClock()
    cache = InMemoryCacheRepo(clock)
    await cache.set("k", CachedResponse(200, "{}", "application/json", clock()), ttl_s=10)
    assert await cache.get("k") is not None
    clock.advance(11)
    assert await cache.get("k") is None


async def test_rate_limiter_token_bucket() -> None:
    clock = FakeClock()
    limiter = InMemoryRateLimitRepo(clock)
    assert await limiter.acquire(SourceName.S2, rate_per_s=1.0, burst=1) == 0.0
    wait = await limiter.acquire(SourceName.S2, rate_per_s=1.0, burst=1)
    assert wait == pytest.approx(1.0)
    clock.advance(1.0)
    assert await limiter.acquire(SourceName.S2, rate_per_s=1.0, burst=1) == 0.0


async def test_circuit_breaker_opens_and_closes() -> None:
    clock = FakeClock()
    breaker = InMemoryCircuitBreakerRepo(clock)
    assert await breaker.record_failure(SourceName.S2) == 1
    assert await breaker.record_failure(SourceName.S2) == 2
    await breaker.trip(SourceName.S2, clock() + timedelta(minutes=10))
    assert await breaker.open_until(SourceName.S2) is not None
    clock.advance(601)
    assert await breaker.open_until(SourceName.S2) is None
    await breaker.record_success(SourceName.S2)
    assert await breaker.record_failure(SourceName.S2) == 1


async def test_fake_source_client_serves_by_any_identifier() -> None:
    paper = make_source_paper(doi="10.1/x", arxiv_id="2101.00001")
    client = FakeSourceClient(SourceName.S2, [paper])
    assert await client.get_paper(Identifier(kind=IdKind.ARXIV, value="2101.00001")) == paper
    assert await client.get_paper(Identifier(kind=IdKind.DOI, value="10.1/other")) is None


async def test_fake_pdf_candidates() -> None:
    candidate = PdfCandidate(url="https://arxiv.org/pdf/2101.00001", source=SourceName.ARXIV)
    provider = FakePdfCandidateProvider({"arxiv:2101.00001": [candidate]})
    assert await provider.pdf_candidates(ExternalIds(arxiv_id="2101.00001")) == [candidate]
    assert await provider.pdf_candidates(ExternalIds(doi="10.1/none")) == []


async def test_recording_enqueuer_deduplicates_per_paper() -> None:
    enqueue = RecordingEnqueuer()
    paper_id = uuid.uuid4()
    first = await enqueue(
        paper_id=paper_id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.exploration(2),
        depth=2,
        exploration_run_id=None,
        enqueued_by=None,
    )
    second = await enqueue(
        paper_id=paper_id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.USER_ADDED,
        depth=0,
        exploration_run_id=None,
        enqueued_by=None,
    )
    assert first == second
    assert (enqueue.items[paper_id].priority, enqueue.items[paper_id].depth) == (100, 0)
