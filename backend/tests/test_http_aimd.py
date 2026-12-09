"""Tests for the AIMD rate adaptation of S2 and the S2 circuit-breaker default threshold, at the
``paperz.core.http`` layer. Everything runs against respx with a fake clock and a recording
sleep — no live network, no real waiting.

The in-memory ``InMemoryRateLimitRepo`` fake does not implement the optional
``AdaptiveRateLimitRepo`` extension, so these tests use :class:`AdaptiveFakeLimiter`, an
in-memory limiter that mirrors :class:`~paperz.core.source_repos.PgRateLimitRepo`'s AIMD
semantics (the Postgres behaviour itself is covered by ``test_source_repos_aimd.py``).
"""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import Clock, InMemoryRateLimitRepo
from paperz.contracts.repos import RateLimitRepo
from paperz.contracts.sources import SourceUnavailable
from paperz.core.http import (
    BREAKER_FAILURE_THRESHOLD,
    BREAKER_OPEN_S,
    MAX_ATTEMPTS,
    S2_BREAKER_FAILURE_THRESHOLD,
    SourceHttpClient,
    default_breaker_threshold,
)
from paperz.core.ratelimit import (
    ADAPTIVE_RATE_SOURCES,
    AIMD_DECREASE_FACTOR,
    CACHE_TTL_S,
    RATE_LIMITS,
    aimd_floor,
    aimd_increase_step,
)
from tests.fixture_support import Harness, key_for, mocked_sources

S2_PAPER_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:10.1/x"
CROSSREF_URL = "https://api.crossref.org/works/10.1/x"


class AdaptiveFakeLimiter(InMemoryRateLimitRepo):
    """In-memory token bucket + AIMD, mirroring ``PgRateLimitRepo``'s semantics.

    ``acquire`` refills with the stored rate clamped into ``[floor, max]`` (NULL = max), and
    ``adjust_rate`` applies the same multiplicative-decrease / additive-increase rules as the
    Postgres implementation.
    """

    def __init__(self, clock: Clock) -> None:
        super().__init__(clock)
        self.rates: dict[SourceName, float] = {}
        self.adjust_calls: list[tuple[SourceName, bool]] = []

    async def acquire(self, source: SourceName, rate_per_s: float, burst: int) -> float:
        floor = aimd_floor(rate_per_s)
        stored = self.rates.get(source)
        effective = rate_per_s if stored is None else min(max(stored, floor), rate_per_s)
        self.rates[source] = effective
        return await super().acquire(source, effective, burst)

    async def adjust_rate(
        self, source: SourceName, *, max_rate_per_s: float, throttled: bool
    ) -> float:
        self.adjust_calls.append((source, throttled))
        floor = aimd_floor(max_rate_per_s)
        step = aimd_increase_step(max_rate_per_s)
        current = self.rates.get(source, max_rate_per_s)
        current = min(max(current, floor), max_rate_per_s)
        new = current * AIMD_DECREASE_FACTOR if throttled else current + step
        new = min(max(new, floor), max_rate_per_s)
        self.rates[source] = new
        return new


def make_http(h: Harness, source: SourceName, limiter: RateLimitRepo) -> SourceHttpClient:
    return SourceHttpClient(
        source,
        h.http,
        cache=h.cache,
        rate_limiter=limiter,
        breaker=h.breaker,
        rate=RATE_LIMITS[source],
        cache_ttl_s=CACHE_TTL_S[source],
        clock=h.clock,
        sleep=h.sleep,
        rng=h.rng,
        on_trip=h.on_trip,
    )


def test_aimd_constants_and_helpers() -> None:
    assert SourceName.S2 in ADAPTIVE_RATE_SOURCES and len(ADAPTIVE_RATE_SOURCES) == 1
    assert aimd_floor(0.8) == pytest.approx(0.1)
    assert aimd_increase_step(0.8) == pytest.approx(0.04)
    # S2's breaker default is raised, other sources keep the plain threshold.
    assert default_breaker_threshold(SourceName.S2) == S2_BREAKER_FAILURE_THRESHOLD == 20
    assert default_breaker_threshold(SourceName.CROSSREF) == BREAKER_FAILURE_THRESHOLD == 5


async def test_429_halves_the_rate_and_2xx_raises_it_again() -> None:
    h = Harness()
    limiter = AdaptiveFakeLimiter(h.clock)
    http = make_http(h, SourceName.S2, limiter)
    seq = [429, 200]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        status = seq[min(calls["n"], len(seq) - 1)]
        calls["n"] += 1
        return httpx.Response(status, json={}, request=request)

    max_rate = RATE_LIMITS[SourceName.S2].rate_per_s
    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 200
    # 429 -> halve (0.8 -> 0.4), then 2xx -> +step (0.4 + 0.04 = 0.44).
    assert limiter.adjust_calls == [(SourceName.S2, True), (SourceName.S2, False)]
    assert limiter.rates[SourceName.S2] == pytest.approx(max_rate * 0.5 + max_rate / 20)
    await h.aclose()


async def test_aimd_rate_never_exceeds_the_configured_max_and_never_below_the_floor() -> None:
    h = Harness()
    limiter = AdaptiveFakeLimiter(h.clock)
    http = make_http(h, SourceName.S2, limiter)
    max_rate = RATE_LIMITS[SourceName.S2].rate_per_s
    floor = aimd_floor(max_rate)
    step = aimd_increase_step(max_rate)

    # Start at the floor (as if many 429s had halved it down): successes climb by one step each
    # and are capped at the configured max.
    limiter.rates[SourceName.S2] = floor
    calls = {"n": 0}

    def ok(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"ok": True}, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): ok}):
        for expected_n in range(1, 30):
            # cacheable=False: a cached 200 would not reach the HTTP layer (no AIMD note).
            await http.request("GET", S2_PAPER_URL, cacheable=False)
            expected = min(max_rate, floor + expected_n * step)
            assert limiter.rates[SourceName.S2] == pytest.approx(expected)
    assert limiter.rates[SourceName.S2] == pytest.approx(max_rate)  # capped at the max

    # Now a long run of 429s: the rate halves down to the floor and stays there.
    def throttled(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={}, request=request)

    with (
        mocked_sources([], extra={key_for("GET", S2_PAPER_URL): throttled}),
        pytest.raises(SourceUnavailable),
    ):
        await http.request("GET", S2_PAPER_URL)  # retries exhausted -> defer, not fail
    assert limiter.rates[SourceName.S2] == pytest.approx(floor)
    # 6 attempts, each a 429: 6 halvings from 0.8 -> 0.0125 -> clamped to the floor 0.1.
    assert limiter.adjust_calls[-MAX_ATTEMPTS:] == [(SourceName.S2, True)] * MAX_ATTEMPTS
    await h.aclose()


async def test_s2_default_threshold_20_survives_429_streaks_but_trips_on_an_outage() -> None:
    """With the S2 default threshold (20), a stream of 429s does not trip the breaker quickly:
    19 consecutive failures leave it closed, the 20th trips it (an outage would be 100% 5xx)."""
    h = Harness()
    limiter = AdaptiveFakeLimiter(h.clock)
    http = make_http(h, SourceName.S2, limiter)
    calls = {"n": 0}

    def throttled(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, json={}, request=request)

    with (
        mocked_sources([], extra={key_for("GET", S2_PAPER_URL): throttled}),
        pytest.raises(SourceUnavailable) as exc_info,
    ):
        # Three requests x 6 attempts = 18 consecutive 429s: no trip, retries exhausted each time.
        for _ in range(3):
            with pytest.raises(SourceUnavailable):
                await http.request("GET", S2_PAPER_URL)
        await http.request("GET", S2_PAPER_URL)  # 19th, 20th failure -> trips here
    assert calls["n"] == 3 * MAX_ATTEMPTS + 2
    assert h.trips, "the 20th consecutive failure must trip the breaker"
    assert h.trips[0][0] == SourceName.S2
    assert exc_info.value.retry_after_s == BREAKER_OPEN_S
    # The rate was halved on every 429 down to the floor (AIMD), never above the max.
    assert limiter.rates[SourceName.S2] == pytest.approx(
        aimd_floor(RATE_LIMITS[SourceName.S2].rate_per_s)
    )
    await h.aclose()


async def test_explicit_breaker_threshold_still_wins_for_s2() -> None:
    """An explicitly passed threshold is honoured
    (``review_s2_batching/test_explore_prefetch.py`` passes 2)."""
    h = Harness()
    limiter = AdaptiveFakeLimiter(h.clock)
    http = SourceHttpClient(
        SourceName.S2,
        h.http,
        cache=h.cache,
        rate_limiter=limiter,
        breaker=h.breaker,
        rate=RATE_LIMITS[SourceName.S2],
        cache_ttl_s=CACHE_TTL_S[SourceName.S2],
        clock=h.clock,
        sleep=h.sleep,
        rng=h.rng,
        on_trip=h.on_trip,
        breaker_threshold=2,
    )
    calls = {"n": 0}

    def throttled(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, json={}, request=request)

    with (
        mocked_sources([], extra={key_for("GET", S2_PAPER_URL): throttled}),
        pytest.raises(SourceUnavailable) as exc_info,
    ):
        await http.request("GET", S2_PAPER_URL)
    assert calls["n"] == 2
    assert exc_info.value.retry_after_s == BREAKER_OPEN_S
    assert h.trips
    await h.aclose()


async def test_non_adaptive_sources_never_adjust_the_rate() -> None:
    """AIMD is S2-only: a 429 from another source does not touch the bucket rate."""
    h = Harness()
    limiter = AdaptiveFakeLimiter(h.clock)
    http = make_http(h, SourceName.CROSSREF, limiter)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429 if calls["n"] == 1 else 200, json={}, request=request)

    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): handler}):
        response = await http.request("GET", CROSSREF_URL)
    assert response.status_code == 200
    assert limiter.adjust_calls == []  # CROSSREF is not in ADAPTIVE_RATE_SOURCES: no AIMD
    await h.aclose()


async def test_plain_in_memory_limiter_skips_aimd_without_error() -> None:
    """The contract fake (no adjust_rate) is simply skipped: 429/2xx work as before."""
    h = Harness()  # h.limiter is the plain InMemoryRateLimitRepo
    http = make_http(h, SourceName.S2, h.limiter)
    seq = [429, 200]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        status = seq[min(calls["n"], len(seq) - 1)]
        calls["n"] += 1
        return httpx.Response(status, json={"ok": status == 200}, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 200
    assert calls["n"] == 2
    await h.aclose()
