"""Sprint 5 follow-up S2: external API usage (``source_usage_daily``, ``GET /usage/sources``).

- Recording in ``SourceHttpClient`` (respx + in-memory repos + a recording usage double, no
  network): one event per HTTP attempt with its outcome and latency (success, 404, other 4xx,
  429, 5xx, network error), cache hits (response cache and S2's per-identifier cache), breaker
  rejections, the UTC day, and a failing recorder never breaking the request.
- ``PgSourceUsageRecorder`` against the test database: the upsert sums, concurrent increments,
  the statement's cost, and the HTTP client writing real rows end to end.
- The endpoint: per-source and per-day aggregation, the date range, the breaker state, auth.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.admin.source_usage import EXTERNAL_SOURCES, aggregate_source_usage
from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import SourceName, UserRole
from paperz.contracts.sources import Identifier, IdKind, SourceUnavailable
from paperz.core.http import MAX_ATTEMPTS, SourceHttpClient
from paperz.core.ratelimit import CACHE_TTL_S, RATE_LIMITS
from paperz.core.source_usage import (
    PgSourceUsageRecorder,
    SourceOutcome,
    SourceUsageRecorder,
    outcome_for_status,
)
from paperz.models.source_breakers import SourceBreaker
from paperz.models.source_usage import SourceUsageDaily
from paperz.schemas.usage import SourceUsageGroup, SourceUsageResponse
from paperz.sources.semantic_scholar import BATCH_FIELDS, PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

CROSSREF_URL = "https://api.crossref.org/works/10.1/x"
S2_BASE = "https://api.semanticscholar.org/graph/v1"
DAY = date(2026, 12, 7)


# --------------------------------------------------------------------------- test doubles


@dataclass(frozen=True)
class Event:
    source: str
    outcome: SourceOutcome
    day: date
    elapsed_ms: int
    count: int


class RecordingUsage:
    """A ``SourceUsageRecorder`` that keeps every call (and receives nothing else: no URL, no
    key, no body can reach it, by its signature)."""

    def __init__(self) -> None:
        self.events: list[Event] = []

    async def record(
        self,
        source: str,
        outcome: SourceOutcome,
        *,
        day: date,
        elapsed_ms: int = 0,
        count: int = 1,
    ) -> None:
        self.events.append(Event(source, outcome, day, elapsed_ms, count))

    def outcomes(self) -> list[SourceOutcome]:
        return [event.outcome for event in self.events]


class FailingUsage:
    async def record(
        self,
        source: str,
        outcome: SourceOutcome,
        *,
        day: date,
        elapsed_ms: int = 0,
        count: int = 1,
    ) -> None:
        raise RuntimeError("database is gone")


class StepTimer:
    """A monotonic timer advancing ``step_s`` per read: each attempt measures ``step_s``."""

    def __init__(self, step_s: float = 0.12) -> None:
        self.now = 1000.0
        self.step_s = step_s

    def __call__(self) -> float:
        self.now += self.step_s
        return self.now


def usage_http(
    h: Harness,
    source: SourceName,
    usage: SourceUsageRecorder,
    *,
    breaker_threshold: int | None = None,
) -> SourceHttpClient:
    return SourceHttpClient(
        source,
        h.http,
        cache=h.cache,
        rate_limiter=h.limiter,
        breaker=h.breaker,
        rate=RATE_LIMITS[source],
        cache_ttl_s=CACHE_TTL_S[source],
        clock=h.clock,
        sleep=h.sleep,
        rng=h.rng,
        usage=usage,
        timer=StepTimer(),
        breaker_threshold=breaker_threshold,
    )


def harness_on(day: date) -> Harness:
    h = Harness()
    h.clock.now = datetime(day.year, day.month, day.day, 10, 30, tzinfo=UTC)
    return h


# --------------------------------------------------------------------------- outcome mapping


@pytest.mark.parametrize(
    ("status", "outcome"),
    [
        (200, SourceOutcome.OK),
        (204, SourceOutcome.OK),
        (404, SourceOutcome.NOT_FOUND),
        (429, SourceOutcome.RATE_LIMITED),
        (400, SourceOutcome.CLIENT_ERROR),
        (403, SourceOutcome.CLIENT_ERROR),
        (500, SourceOutcome.SERVER_ERROR),
        (503, SourceOutcome.SERVER_ERROR),
        (302, SourceOutcome.SERVER_ERROR),
    ],
)
def test_outcome_for_status(status: int, outcome: SourceOutcome) -> None:
    assert outcome_for_status(status) == outcome


# --------------------------------------------------------------------------- recording (no DB)


async def test_success_records_one_ok_with_its_latency_on_the_utc_day() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)
    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={})}):
        response = await http.request("GET", CROSSREF_URL)
    assert response.status_code == 200
    assert usage.events == [Event("crossref", SourceOutcome.OK, DAY, 120, 1)]
    await h.aclose()


async def test_the_day_is_the_utc_day_of_the_clock() -> None:
    h = Harness()
    # 00:30 on Dec 8 in UTC+2 is still Dec 7 in UTC.
    h.clock.now = datetime(2026, 12, 8, 0, 30, tzinfo=UTC) - timedelta(hours=2)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)
    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={})}):
        await http.request("GET", CROSSREF_URL)
    assert usage.events[0].day == date(2026, 12, 7)
    await h.aclose()


async def test_429_then_success_records_each_attempt() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.S2, usage)
    statuses = iter([429, 429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json={}, request=request)

    url = f"{S2_BASE}/paper/DOI:10.1/x"
    with mocked_sources([], extra={key_for("GET", url): handler}):
        response = await http.request("GET", url)
    assert response.status_code == 200
    assert usage.outcomes() == [
        SourceOutcome.RATE_LIMITED,
        SourceOutcome.RATE_LIMITED,
        SourceOutcome.OK,
    ]
    assert all(event.elapsed_ms == 120 and event.source == "s2" for event in usage.events)
    await h.aclose()


async def test_5xx_until_the_breaker_trips_then_breaker_open() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)  # breaker threshold 5

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, request=request)

    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): handler}):
        with pytest.raises(SourceUnavailable):
            await http.request("GET", CROSSREF_URL, cacheable=False)
        with pytest.raises(SourceUnavailable):
            await http.request("GET", CROSSREF_URL, cacheable=False)
    assert usage.outcomes() == [SourceOutcome.SERVER_ERROR] * 5 + [SourceOutcome.BREAKER_OPEN]
    # A refused call never reached the network: no latency.
    assert usage.events[-1].elapsed_ms == 0
    await h.aclose()


async def test_retries_exhausted_records_every_attempt() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.S2, usage, breaker_threshold=100)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, request=request)

    url = f"{S2_BASE}/paper/DOI:10.1/x"
    with mocked_sources([], extra={key_for("GET", url): handler}), pytest.raises(SourceUnavailable):
        await http.request("GET", url)
    assert usage.outcomes() == [SourceOutcome.SERVER_ERROR] * MAX_ATTEMPTS
    await h.aclose()


async def test_network_error_is_recorded() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("connection refused", request=request)
        if calls["n"] == 2:
            raise httpx.ReadTimeout("too slow", request=request)
        return httpx.Response(200, json={}, request=request)

    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): handler}):
        await http.request("GET", CROSSREF_URL)
    assert usage.outcomes() == [
        SourceOutcome.NETWORK_ERROR,
        SourceOutcome.NETWORK_ERROR,
        SourceOutcome.OK,
    ]
    assert usage.events[0].elapsed_ms == 120
    await h.aclose()


async def test_404_and_other_4xx_are_definitive_answers() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)
    other = "https://api.crossref.org/works/10.1/bad"
    with mocked_sources(
        [],
        extra={
            key_for("GET", CROSSREF_URL): httpx.Response(404, json={}),
            key_for("GET", other): httpx.Response(400, json={}),
        },
    ):
        assert (await http.request("GET", CROSSREF_URL)).status_code == 404
        assert (await http.request("GET", other)).status_code == 400
    assert usage.outcomes() == [SourceOutcome.NOT_FOUND, SourceOutcome.CLIENT_ERROR]
    await h.aclose()


async def test_response_cache_hit_is_recorded_without_latency() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    http = usage_http(h, SourceName.CROSSREF, usage)
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={"ok": True})},
    ):
        await http.request("GET", CROSSREF_URL)
        await http.request("GET", CROSSREF_URL)
    assert len(seen) == 1
    assert usage.events == [
        Event("crossref", SourceOutcome.OK, DAY, 120, 1),
        Event("crossref", SourceOutcome.CACHE_HIT, DAY, 0, 1),
    ]
    await h.aclose()


async def test_s2_per_identifier_cache_hits_are_recorded() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    s2 = SemanticScholarClient(usage_http(h, SourceName.S2, usage), cache=h.cache)
    identifier = Identifier(kind=IdKind.DOI, value="10.9999/one")
    url = f"{S2_BASE}/paper/DOI:10.9999/one?fields={PAPER_FIELDS}"
    body = {"paperId": "a" * 40, "externalIds": {"DOI": "10.9999/one"}, "title": "One"}
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, json=body)}):
        first = await s2.get_paper(identifier)
        second = await s2.get_paper(identifier)
    assert first is not None and second is not None and second.title == "One"
    assert usage.outcomes() == [SourceOutcome.OK, SourceOutcome.CACHE_HIT]
    await h.aclose()


async def test_s2_batch_records_the_requests_its_cache_saved() -> None:
    h = harness_on(DAY)
    usage = RecordingUsage()
    s2 = SemanticScholarClient(usage_http(h, SourceName.S2, usage), cache=h.cache, batch_size=2)
    ids = [Identifier(kind=IdKind.DOI, value=f"10.9999/b{i}") for i in range(5)]

    def handler(request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)["ids"]
        items = [
            {
                "paperId": f"{i:040d}",
                "externalIds": {"DOI": pid.removeprefix("DOI:")},
                "references": [],
                "referenceCount": 0,
            }
            for i, pid in enumerate(asked)
        ]
        return httpx.Response(200, json=items, request=request)

    batch_url = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"
    with mocked_sources([], extra={key_for("POST", batch_url): handler}):
        await s2.get_papers(ids)  # 3 requests (2 + 2 + 1 ids)
        await s2.get_papers(ids)  # all cached: the 3 requests are saved
    assert usage.outcomes() == [SourceOutcome.OK] * 3 + [SourceOutcome.CACHE_HIT]
    assert usage.events[-1].count == 3
    await h.aclose()


async def test_a_failing_recorder_never_breaks_the_request(
    caplog: pytest.LogCaptureFixture,
) -> None:
    h = harness_on(DAY)
    http = usage_http(h, SourceName.CROSSREF, FailingUsage())
    with (
        caplog.at_level(logging.WARNING, logger="paperz.core.http"),
        mocked_sources([], extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={})}),
    ):
        first = await http.request("GET", CROSSREF_URL)
        cached = await http.request("GET", CROSSREF_URL)
    assert first.status_code == cached.status_code == 200
    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        "usage of crossref not recorded (ok): RuntimeError",
        "usage of crossref not recorded (cache_hit): RuntimeError",
    ]
    await h.aclose()


async def test_without_a_recorder_nothing_is_recorded() -> None:
    h = harness_on(DAY)
    http = h.source_http(SourceName.CROSSREF)
    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={})}):
        assert (await http.request("GET", CROSSREF_URL)).status_code == 200
    await h.aclose()


# --------------------------------------------------------------------------- Postgres recorder


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A real sessionmaker (the recorder commits its own transactions); the usage table is
    emptied before and after each test."""
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    async with sessionmaker.begin() as session:
        await session.execute(delete(SourceUsageDaily))
    yield sessionmaker
    async with sessionmaker.begin() as session:
        await session.execute(delete(SourceUsageDaily))
    await engine.dispose()


async def _rows(
    sessionmaker: async_sessionmaker[AsyncSession],
) -> dict[tuple[date, str, str], tuple[int, int]]:
    async with sessionmaker() as session:
        result = await session.execute(select(SourceUsageDaily))
        return {
            (row.day, row.source, row.outcome): (row.requests, row.total_ms)
            for row in result.scalars()
        }


@pytest.mark.db
async def test_pg_recorder_upserts_and_sums(pg: async_sessionmaker[AsyncSession]) -> None:
    recorder = PgSourceUsageRecorder(pg)
    await recorder.record("s2", SourceOutcome.OK, day=DAY, elapsed_ms=200)
    await recorder.record("s2", SourceOutcome.OK, day=DAY, elapsed_ms=300)
    await recorder.record("s2", SourceOutcome.CACHE_HIT, day=DAY, count=4)
    await recorder.record("s2", SourceOutcome.OK, day=DAY + timedelta(days=1), elapsed_ms=50)
    await recorder.record("crossref", SourceOutcome.RATE_LIMITED, day=DAY, elapsed_ms=10)
    assert await _rows(pg) == {
        (DAY, "s2", "ok"): (2, 500),
        (DAY, "s2", "cache_hit"): (4, 0),
        (DAY + timedelta(days=1), "s2", "ok"): (1, 50),
        (DAY, "crossref", "rate_limited"): (1, 10),
    }


@pytest.mark.db
async def test_pg_recorder_concurrent_increments_are_exact(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    recorder = PgSourceUsageRecorder(pg)
    await asyncio.gather(
        *(recorder.record("s2", SourceOutcome.OK, day=DAY, elapsed_ms=10) for _ in range(20))
    )
    assert await _rows(pg) == {(DAY, "s2", "ok"): (20, 200)}


@pytest.mark.db
async def test_pg_recorder_statement_is_cheap(pg: async_sessionmaker[AsyncSession]) -> None:
    """The overhead each request pays: one upsert in its own transaction. Measured over 200
    sequential records on the test database (a pooled engine, as in production)."""
    engine = create_async_engine(_db_url())
    recorder = PgSourceUsageRecorder(async_sessionmaker(engine, expire_on_commit=False))
    try:
        await recorder.record("s2", SourceOutcome.OK, day=DAY)  # warm the pool
        n = 200
        started = time.perf_counter()
        for _ in range(n):
            await recorder.record("s2", SourceOutcome.OK, day=DAY, elapsed_ms=1)
        mean_ms = (time.perf_counter() - started) * 1000 / n
    finally:
        await engine.dispose()
    print(f"\nsource usage upsert: mean {mean_ms:.2f} ms over {n} records")
    assert mean_ms < 25.0
    assert (await _rows(pg))[(DAY, "s2", "ok")] == (n + 1, n)


@pytest.mark.db
async def test_http_client_writes_rows_and_the_aggregate_reads_them(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    h = harness_on(DAY)
    http = usage_http(h, SourceName.CROSSREF, PgSourceUsageRecorder(pg))
    statuses = iter([429, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json={}, request=request)

    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): handler}):
        await http.request("GET", CROSSREF_URL)
        await http.request("GET", CROSSREF_URL)  # cache hit
    await h.aclose()
    assert await _rows(pg) == {
        (DAY, "crossref", "rate_limited"): (1, 120),
        (DAY, "crossref", "ok"): (1, 120),
        (DAY, "crossref", "cache_hit"): (1, 0),
    }
    async with pg() as session:
        usage = await aggregate_source_usage(session, SourceUsageGroup.SOURCE, DAY, None)
    crossref = next(bucket for bucket in usage.buckets if bucket.key == "crossref")
    assert (crossref.requests, crossref.cache_hits, crossref.rate_limited) == (2, 1, 1)
    assert crossref.mean_latency_ms == pytest.approx(120.0)
    assert crossref.cache_hit_rate == pytest.approx(1 / 3)


# --------------------------------------------------------------------------- GET /usage/sources


def _row(
    day: date, source: str, outcome: str, requests: int, total_ms: int = 0
) -> SourceUsageDaily:
    return SourceUsageDaily(
        day=day, source=source, outcome=outcome, requests=requests, total_ms=total_ms
    )


@pytest.fixture
async def usage_rows(db: AsyncSession) -> datetime:
    """A week of usage (rolled back with the test): S2 busy and throttled, Crossref with a
    server error and a cache hit, Unpaywall's breaker open. Returns when it closes."""
    await db.execute(delete(SourceUsageDaily))
    await db.execute(delete(SourceBreaker))
    d1, d2, d3 = DAY - timedelta(days=2), DAY - timedelta(days=1), DAY
    db.add_all(
        [
            _row(d1, "s2", "ok", 10, 4_000),
            _row(d1, "s2", "rate_limited", 5, 1_000),
            _row(d2, "s2", "ok", 20, 8_000),
            _row(d2, "s2", "cache_hit", 30),
            _row(d2, "s2", "not_found", 5, 1_000),
            _row(d3, "crossref", "ok", 8, 1_600),
            _row(d3, "crossref", "server_error", 2, 400),
            _row(d3, "crossref", "network_error", 1, 0),
            _row(d3, "crossref", "client_error", 1, 0),
            _row(d3, "crossref", "cache_hit", 12),
            _row(d3, "unpaywall", "breaker_open", 3),
            # Outside the range used below.
            _row(DAY - timedelta(days=10), "s2", "ok", 1_000, 1_000),
            _row(DAY + timedelta(days=1), "s2", "ok", 1_000, 1_000),
        ]
    )
    until = datetime.now(UTC) + timedelta(minutes=10)
    db.add(SourceBreaker(source=SourceName.UNPAYWALL, consecutive_failures=5, open_until=until))
    db.add(
        SourceBreaker(
            source=SourceName.ARXIV,
            consecutive_failures=0,
            open_until=datetime.now(UTC) - timedelta(hours=1),  # expired: closed
        )
    )
    await db.flush()
    return until


RANGE = {"from": (DAY - timedelta(days=6)).isoformat(), "to": (DAY + timedelta(days=1)).isoformat()}


@pytest.mark.db
async def test_usage_by_source(
    client: httpx.AsyncClient, authed: None, usage_rows: datetime
) -> None:
    response = await client.get("/api/v1/usage/sources", params=RANGE)
    assert response.status_code == 200
    usage = SourceUsageResponse.model_validate(response.json())
    assert usage.group == SourceUsageGroup.SOURCE
    assert usage.from_ == DAY - timedelta(days=6) and usage.to == DAY + timedelta(days=1)
    assert response.json()["from"] == RANGE["from"]
    assert [bucket.key for bucket in usage.buckets] == [s.value for s in EXTERNAL_SOURCES]

    s2, crossref, arxiv, _biorxiv, pubmed, unpaywall = usage.buckets
    # S2: 10 ok + 5 rate-limited + 20 ok + 5 not found = 40 requests, 30 cache hits.
    assert (s2.requests, s2.cache_hits, s2.errors, s2.rate_limited) == (40, 30, 0, 5)
    assert s2.cache_hit_rate == pytest.approx(30 / 70)
    assert s2.mean_latency_ms == pytest.approx(14_000 / 40)
    assert s2.outcomes.ok == 30 and s2.outcomes.not_found == 5
    assert [(p.day, p.requests, p.cache_hits, p.rate_limited) for p in s2.days] == [
        (DAY - timedelta(days=2), 15, 0, 5),
        (DAY - timedelta(days=1), 25, 30, 0),
    ]
    assert s2.breaker_open_until is None

    # Crossref: errors = server + network + client.
    assert (crossref.requests, crossref.errors, crossref.cache_hits) == (12, 4, 12)
    assert crossref.mean_latency_ms == pytest.approx(2_000 / 12)
    assert [p.errors for p in crossref.days] == [4]

    # Sources never called have zeros and no rates.
    assert (pubmed.requests, pubmed.cache_hit_rate, pubmed.mean_latency_ms) == (0, None, None)
    assert pubmed.days == []
    assert arxiv.breaker_open_until is None  # its trip expired

    # Unpaywall: only refused calls (no request left), and the breaker is open.
    assert unpaywall.requests == 0 and unpaywall.outcomes.breaker_open == 3
    assert unpaywall.mean_latency_ms is None and unpaywall.cache_hit_rate is None
    assert unpaywall.breaker_open_until == usage_rows

    assert (usage.totals.requests, usage.totals.cache_hits, usage.totals.errors) == (52, 42, 4)
    assert usage.totals.rate_limited == 5
    assert usage.totals.outcomes.breaker_open == 3


@pytest.mark.db
async def test_usage_by_day(client: httpx.AsyncClient, authed: None, usage_rows: datetime) -> None:
    response = await client.get("/api/v1/usage/sources", params={**RANGE, "group": "day"})
    usage = SourceUsageResponse.model_validate(response.json())
    assert usage.group == SourceUsageGroup.DAY
    assert [(b.key, b.requests, b.cache_hits, b.errors) for b in usage.buckets] == [
        ((DAY - timedelta(days=2)).isoformat(), 15, 0, 0),
        ((DAY - timedelta(days=1)).isoformat(), 25, 30, 0),
        (DAY.isoformat(), 12, 12, 4),
    ]
    assert all(b.days == [] and b.breaker_open_until is None for b in usage.buckets)


@pytest.mark.db
async def test_usage_date_range_bounds(
    client: httpx.AsyncClient, authed: None, usage_rows: datetime
) -> None:
    # One day: [DAY - 1, DAY).
    response = await client.get(
        "/api/v1/usage/sources",
        params={"from": (DAY - timedelta(days=1)).isoformat(), "to": DAY.isoformat()},
    )
    usage = SourceUsageResponse.model_validate(response.json())
    assert (usage.totals.requests, usage.totals.cache_hits) == (25, 30)
    # Unbounded: everything, including the rows outside the week.
    usage = SourceUsageResponse.model_validate((await client.get("/api/v1/usage/sources")).json())
    assert usage.from_ is None and usage.to is None
    assert usage.totals.requests == 52 + 2_000
    # An empty or inverted range is refused.
    for params in (
        {"from": "2026-12-07", "to": "2026-12-07"},
        {"from": "2026-12-08", "to": "2026-12-01"},
    ):
        assert (await client.get("/api/v1/usage/sources", params=params)).status_code == 422
    assert (await client.get("/api/v1/usage/sources", params={"group": "model"})).status_code == 422


@pytest.mark.db
async def test_usage_with_no_rows(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await db.execute(delete(SourceUsageDaily))
    usage = SourceUsageResponse.model_validate(
        (await client.get("/api/v1/usage/sources", params=RANGE)).json()
    )
    assert len(usage.buckets) == len(EXTERNAL_SOURCES)
    assert all(bucket.requests == 0 and bucket.days == [] for bucket in usage.buckets)
    assert usage.totals.requests == 0 and usage.totals.cache_hit_rate is None


@pytest.fixture
def member(api_app: FastAPI) -> Iterator[None]:
    api_app.dependency_overrides[current_user] = lambda: AuthenticatedUser(
        id=uuid.uuid4(), email="grace@example.com", name="Grace", role=UserRole.MEMBER, via="token"
    )
    yield
    api_app.dependency_overrides.pop(current_user, None)


@pytest.mark.db
async def test_usage_requires_an_admin(client: httpx.AsyncClient, api_app: FastAPI) -> None:
    assert (await client.get("/api/v1/usage/sources")).status_code == 401


@pytest.mark.db
async def test_usage_refuses_members(client: httpx.AsyncClient, member: None) -> None:
    assert (await client.get("/api/v1/usage/sources")).status_code == 403
