"""B1 review: explore prefetch behaviour (database tests, respx for S2).

Checks from the brief: the prefetch must not fail the step under throttling (SourceUnavailable,
rate limiter, circuit breaker), and must not waste batch capacity by sending several ids per
cited paper when one would do.
"""

import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext
from paperz.core.ratelimit import RATE_LIMITS
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.explore import ExploreStep
from paperz.sources.semantic_scholar import BATCH_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

pytestmark = pytest.mark.db

S2_BASE = "https://api.semanticscholar.org/graph/v1"
BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"
S2_HOST = "api.semanticscholar.org"


def make_ctx(
    session: AsyncSession,
    paper_id: uuid.UUID,
    *,
    depth: int = 0,
    enqueuer: RecordingEnqueuer | None = None,
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=None,
        session=session,
        enqueue=enqueuer or RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


async def add_paper(session: AsyncSession, **kwargs: Any) -> Paper:
    paper = Paper(**kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def test_prefetch_of_n_cited_papers_costs_at_most_ceil_n_over_batch_size_requests(
    db_session: AsyncSession,
) -> None:
    """40 cited papers, each with 3 ids (DOI + arXiv + S2). One id per paper would need a single
    40-id batch (batch_size=100); sending all ids per paper needs ceil(120/100) = 2 requests —
    wasted batch capacity that the task brief explicitly flags ('one id per paper should
    suffice')."""
    seed = await add_paper(
        db_session, title="seed", doi="10.5555/rev-seed", min_depth=0, status=PaperStatus.EXPLORING
    )
    n = 40
    for i in range(n):
        cited = await add_paper(
            db_session,
            title=f"ref {i}",
            doi=f"10.5555/rev-r{i}",
            arxiv_id=f"2101.{i:05d}",
            s2_id=f"{i + 1:040x}",
            min_depth=9,
            status=PaperStatus.QUEUED,
        )
        db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()

    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache)
    batch_requests: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        batch_requests.append(body["ids"])
        return httpx.Response(200, json=[None] * len(body["ids"]), request=request)

    enqueuer = RecordingEnqueuer()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): handler}):
        result = await ExploreStep(clients={SourceName.S2: s2}).run(
            make_ctx(db_session, seed.id, enqueuer=enqueuer)
        )
    assert result.outcome == "continue"
    assert len(enqueuer.items) == n
    total_ids = sum(len(ids) for ids in batch_requests)
    # Integrator: this line originally pinned the defect itself (``3 * n``: all ids sent); the
    # finding's fix is one id per paper.
    assert total_ids == n
    assert len(batch_requests) <= -(-n // 100), (
        f"prefetch of {n} cited papers made {len(batch_requests)} batch requests "
        f"({total_ids} ids); one id per paper needs at most 1 (ceil({n}/100))"
    )
    await h.aclose()


async def test_throttled_prefetch_does_not_fail_explore_and_trips_the_breaker(
    db_session: AsyncSession,
) -> None:
    """The prefetch goes through the real HTTP layer: 429s count towards the circuit breaker and
    end in SourceUnavailable, which explore must swallow (children resolve individually later)."""
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/rev-t-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    cited = await add_paper(
        db_session, title="ref", doi="10.5555/rev-t-r", min_depth=9, status=PaperStatus.QUEUED
    )
    db_session.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()

    h = Harness()
    # Trip the breaker after 2 consecutive 429s.
    s2 = SemanticScholarClient(
        h.source_http(SourceName.S2, rate=RATE_LIMITS[SourceName.S2], breaker_threshold=2),
        cache=h.cache,
    )
    seen: list[httpx.Request] = []

    def throttled(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(429, json={"error": "slow down"}, request=request)

    enqueuer = RecordingEnqueuer()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): throttled}):
        result = await ExploreStep(clients={SourceName.S2: s2}).run(
            make_ctx(db_session, seed.id, enqueuer=enqueuer)
        )
    assert result.outcome == "continue", "a throttled prefetch must not fail explore"
    assert set(enqueuer.items) == {cited.id}, "the child is still enqueued"
    assert h.trips, "the circuit breaker should have tripped on the prefetch 429s"
    assert len([r for r in seen if r.url.host == S2_HOST]) >= 2
    await h.aclose()


async def test_prefetch_skips_needs_pdf_and_failed_cited_papers(db_session: AsyncSession) -> None:
    """Cited papers that will not be (re-)enqueued must not be prefetched."""
    seed = await add_paper(
        db_session,
        title="seed",
        doi="10.5555/rev-s-seed",
        min_depth=0,
        status=PaperStatus.EXPLORING,
    )
    ok = await add_paper(
        db_session, title="ok", doi="10.5555/rev-s-ok", min_depth=9, status=PaperStatus.QUEUED
    )
    parked = await add_paper(
        db_session, title="np", doi="10.5555/rev-s-np", min_depth=9, status=PaperStatus.NEEDS_PDF
    )
    failed = await add_paper(
        db_session, title="fa", doi="10.5555/rev-s-fa", min_depth=9, status=PaperStatus.FAILED
    )
    for c in (ok, parked, failed):
        db_session.add(Citation(citing_id=seed.id, cited_id=c.id, sources=["s2"]))
    await db_session.flush()

    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache)
    batch_requests: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        batch_requests.append(body["ids"])
        return httpx.Response(200, json=[None] * len(body["ids"]), request=request)

    enqueuer = RecordingEnqueuer()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): handler}):
        result = await ExploreStep(clients={SourceName.S2: s2}).run(
            make_ctx(db_session, seed.id, enqueuer=enqueuer)
        )
    assert result.outcome == "continue"
    assert set(enqueuer.items) == {ok.id}
    prefetched = {i for ids in batch_requests for i in ids}
    assert "DOI:10.5555/rev-s-ok" in prefetched
    assert "DOI:10.5555/rev-s-np" not in prefetched
    assert "DOI:10.5555/rev-s-fa" not in prefetched
    await h.aclose()
