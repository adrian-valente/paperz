"""Tests for ``paperz.core.http`` (backoff, Retry-After, cache, circuit breaker) and
``paperz.core.ratelimit``. Everything runs against respx with the in-memory repo fakes, a fake
clock and a recording sleep — no live network, no real waiting."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError, SourceUnavailable
from paperz.core.http import (
    BASE_DELAY_S,
    BREAKER_OPEN_S,
    MAX_ATTEMPTS,
    MAX_DELAY_S,
    SourceHttpClient,
    backoff_delay,
    cache_key,
    parse_retry_after,
    scrub_url,
    user_agent,
)
from paperz.core.ratelimit import RATE_LIMITS, acquire_token, pubmed_rate
from paperz.core.settings import Settings
from paperz.sources.semantic_scholar import PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

S2_PAPER_URL = "https://api.semanticscholar.org/graph/v1/paper/DOI:10.1/x"
CROSSREF_URL = "https://api.crossref.org/works/10.1/x"


def test_backoff_delay_grows_exponentially_and_caps() -> None:
    hi = lambda lo, hi: hi  # noqa: E731  (max jitter: the nominal delay)
    assert backoff_delay(1, hi) == BASE_DELAY_S
    assert backoff_delay(2, hi) == 2.0
    assert backoff_delay(3, hi) == 4.0
    assert backoff_delay(6, hi) == 32.0
    assert backoff_delay(20, hi) == MAX_DELAY_S  # capped at 5 min


def test_backoff_delay_is_full_jitter() -> None:
    lo = lambda lo, hi: lo  # noqa: E731  (min jitter: zero)
    assert backoff_delay(5, lo) == 0.0
    import random

    rng = random.Random(42).uniform
    for attempt in range(1, 12):
        nominal = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1))
        for _ in range(50):
            assert 0.0 <= backoff_delay(attempt, rng) <= nominal


def test_parse_retry_after() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_retry_after("120", now) == 120.0
    assert parse_retry_after("0", now) == 0.0
    assert parse_retry_after(None, now) is None
    assert parse_retry_after("not-a-date", now) is None
    assert parse_retry_after("Wed, 01 Jan 2026 00:02:00 GMT", now) == 120.0
    assert parse_retry_after("Tue, 31 Dec 2025 23:59:00 GMT", now) == 0.0  # past date clamps to 0


def test_scrub_url_redacts_sensitive_params() -> None:
    url = "https://api.unpaywall.org/v2/10.1/x?email=me@example.org&foo=1"
    scrubbed = scrub_url(url)
    assert "me@example.org" not in scrubbed
    assert "foo=1" in scrubbed
    assert scrub_url("https://x.example/p?api_key=k&token=t&key=3") == (
        "https://x.example/p?api_key=%5Bredacted%5D&token=%5Bredacted%5D&key=%5Bredacted%5D"
    )


def test_cache_key_ignores_secrets_but_not_content() -> None:
    base = "https://api.unpaywall.org/v2/10.1/x"
    k1 = cache_key("GET", f"{base}?email=a@x.io", None)
    k2 = cache_key("GET", f"{base}?email=b@y.io", None)
    assert k1 == k2  # the email must not change the key
    assert k1 != cache_key("GET", f"{base}?email=a@x.io&other=1", None)
    assert k1 != cache_key("POST", f"{base}?email=a@x.io", None)
    assert k1 != cache_key("GET", f"{base}?email=a@x.io", b"body")
    assert k1 == cache_key("GET", f"{base}?email=a@x.io", None)


def test_user_agent_includes_contact_email() -> None:
    assert user_agent(Settings(env="test")) == "paperz/0.1.0"
    settings = Settings(env="test", contact_email="team@example.org")
    assert user_agent(settings) == "paperz/0.1.0 (mailto:team@example.org)"


async def test_get_responses_are_cached_and_skip_the_rate_limiter() -> None:
    h = Harness()
    http = h.source_http(SourceName.CROSSREF)
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("GET", CROSSREF_URL): httpx.Response(200, json={"ok": True})},
    ):
        first = await http.request("GET", CROSSREF_URL)
        second = await http.request("GET", CROSSREF_URL)
    assert first.json() == second.json() == {"ok": True}
    assert len(seen) == 1  # the second call was served from the cache
    assert await h.cache.get(cache_key("GET", CROSSREF_URL, None)) is not None
    # Cache hits consume no rate-limit tokens: burst minus the one real request is available.
    burst = RATE_LIMITS[SourceName.CROSSREF].burst
    for _ in range(burst - 1):
        assert await h.limiter.acquire(SourceName.CROSSREF, 5.0, burst) == 0.0
    assert await h.limiter.acquire(SourceName.CROSSREF, 5.0, burst) > 0.0
    await h.aclose()


async def test_post_cache_key_includes_the_body() -> None:
    h = Harness()
    http = h.source_http(SourceName.S2)
    seen: list[httpx.Request] = []
    batch_url = f"https://api.semanticscholar.org/graph/v1/paper/batch?fields={PAPER_FIELDS}"
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("POST", batch_url): httpx.Response(200, json=[{"title": "t"}])},
    ):
        await http.request("POST", batch_url, json_body={"ids": ["DOI:10.1/a"]})
        await http.request("POST", batch_url, json_body={"ids": ["DOI:10.1/a"]})  # cached
        await http.request("POST", batch_url, json_body={"ids": ["DOI:10.1/b"]})  # new body
    assert len(seen) == 2
    await h.aclose()


async def test_5xx_is_retried_with_backoff_then_succeeds() -> None:
    h = Harness()  # rng = midpoint jitter
    http = h.source_http(SourceName.S2)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 200
    assert calls["n"] == 2
    # attempt 1: nominal 1 s, midpoint jitter -> 0.5 s
    assert h.sleep.calls == [pytest.approx(0.5)]
    await h.aclose()


async def test_retry_after_wins_only_when_longer() -> None:
    h = Harness()
    http = h.source_http(SourceName.S2)
    seq = [
        (429, {"retry-after": "30"}),  # computed 0.5 -> Retry-After 30 wins
        (
            429,
            {"retry-after": "1"},
        ),  # computed 1.0 (attempt 2 midpoint) -> not longer, backoff wins
        (200, {}),
    ]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        status, headers = seq[min(calls["n"], len(seq) - 1)]
        calls["n"] += 1
        return httpx.Response(status, json={}, headers=headers, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 200
    assert h.sleep.calls == [pytest.approx(30.0), pytest.approx(1.0)]
    await h.aclose()


async def test_retries_exhausted_raises_source_unavailable() -> None:
    h = Harness()
    # High breaker threshold so the retry budget, not the breaker, is what exhausts here.
    http = h.source_http(SourceName.S2, breaker_threshold=100)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, request=request)

    with (
        mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}),
        pytest.raises(SourceUnavailable) as exc_info,
    ):
        await http.request("GET", S2_PAPER_URL)
    assert calls["n"] == MAX_ATTEMPTS
    assert h.sleep.calls == [pytest.approx(d) for d in (0.5, 1.0, 2.0, 4.0, 8.0)]
    assert exc_info.value.retry_after_s == MAX_DELAY_S
    assert "retries exhausted" in str(exc_info.value)
    await h.aclose()


async def test_timeouts_are_retried() -> None:
    h = Harness()
    http = h.source_http(SourceName.S2)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("boom", request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 200
    assert h.sleep.calls == [pytest.approx(0.5)]
    await h.aclose()


async def test_circuit_breaker_opens_after_5_consecutive_failures_and_is_shared() -> None:
    # Crossref keeps the plain default threshold of 5 (S2's default is higher since T26 — see
    # test_t26_aimd.py).
    h = Harness()
    http_a = h.source_http(SourceName.CROSSREF)
    http_b = h.source_http(SourceName.CROSSREF)  # same breaker repo == "another process"
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] <= 5:
            return httpx.Response(429, request=request)
        return httpx.Response(200, json={"ok": True}, request=request)

    with mocked_sources([], extra={key_for("GET", CROSSREF_URL): handler}):
        with pytest.raises(SourceUnavailable) as exc_info:
            await http_a.request("GET", CROSSREF_URL)
        assert exc_info.value.retry_after_s == BREAKER_OPEN_S
        assert calls["n"] == 5  # tripped on the 5th consecutive 429/5xx
        assert h.trips == [(SourceName.CROSSREF, h.clock() + timedelta(seconds=BREAKER_OPEN_S))]

        # The other "process" sees the open breaker without making any HTTP call.
        with pytest.raises(SourceUnavailable):
            await http_b.request("GET", CROSSREF_URL)
        assert calls["n"] == 5

        # After the 10-minute pause the breaker closes and requests flow again.
        h.clock.advance(BREAKER_OPEN_S + 1)
        response = await http_b.request("GET", CROSSREF_URL)
        assert response.status_code == 200
        assert calls["n"] == 6
        assert await h.breaker.open_until(SourceName.CROSSREF) is None
    await h.aclose()


async def test_404_is_a_definitive_answer_not_a_failure() -> None:
    h = Harness()
    http = h.source_http(SourceName.S2)
    seq = [500, 500, 404]
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        status = seq[min(calls["n"], len(seq) - 1)]
        calls["n"] += 1
        return httpx.Response(status, request=request)

    with mocked_sources([], extra={key_for("GET", S2_PAPER_URL): handler}):
        response = await http.request("GET", S2_PAPER_URL)
    assert response.status_code == 404  # returned, not raised, not retried past it
    assert calls["n"] == 3
    assert h.sleep.calls == [pytest.approx(0.5), pytest.approx(1.0)]
    # the 404 reset the consecutive-failure counter
    assert await h.breaker.record_failure(SourceName.S2) == 1
    await h.aclose()


async def test_rate_limiter_waits_instead_of_failing() -> None:
    h = Harness()
    http = h.source_http(SourceName.S2)  # burst 1
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={
            key_for("GET", S2_PAPER_URL): httpx.Response(200, json={}, request=None),
            key_for("GET", S2_PAPER_URL + "2"): httpx.Response(200, json={}),
        },
    ):
        await http.request("GET", S2_PAPER_URL)  # consumes the burst token
        await http.request("GET", S2_PAPER_URL + "2")  # must wait one S2 interval
    assert len(seen) == 2
    s2_interval = RATE_LIMITS[SourceName.S2].interval_s
    assert h.sleep.calls == [pytest.approx(s2_interval, abs=1e-4)]  # +2us epsilon, see ratelimit
    await h.aclose()


async def test_token_bucket_is_shared_between_clients() -> None:
    """Single-process stand-in for the (deferred) cross-process test: two SourceHttpClients
    sharing one RateLimitRepo never exceed the rate."""
    h = Harness()
    http_a = h.source_http(SourceName.S2)
    http_b = h.source_http(SourceName.S2)
    with mocked_sources(
        [],
        extra={
            key_for("GET", S2_PAPER_URL): httpx.Response(200, json={}),
            key_for("GET", S2_PAPER_URL + "2"): httpx.Response(200, json={}),
        },
    ):
        await http_a.request("GET", S2_PAPER_URL)
        await http_b.request("GET", S2_PAPER_URL + "2")
    s2_interval = RATE_LIMITS[SourceName.S2].interval_s
    assert h.sleep.calls == [pytest.approx(s2_interval, abs=1e-4)]  # exactly one had to wait
    await h.aclose()


async def test_acquire_token_loop_and_ncbi_rates() -> None:
    assert pubmed_rate(None).rate_per_s == 3.0
    assert pubmed_rate("some-key").rate_per_s == 10.0
    h = Harness()
    arxiv = RATE_LIMITS[SourceName.ARXIV]  # 1 req / 3 s, burst 1
    await acquire_token(h.limiter, SourceName.ARXIV, arxiv, sleep=h.sleep)
    assert h.sleep.calls == []  # burst token available immediately
    await acquire_token(h.limiter, SourceName.ARXIV, arxiv, sleep=h.sleep)
    assert h.sleep.calls == [pytest.approx(3.0, abs=1e-4)]
    await h.aclose()


async def test_s2_api_key_travels_in_header_only_and_401_never_falls_back() -> None:
    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), api_key=SecretStr("s2-secret"))
    seen: list[httpx.Request] = []
    # The client always sends ?fields=..., so the fixture key must include it.
    s2_url = f"{S2_PAPER_URL}?fields={PAPER_FIELDS}"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"message": "bad key"}, request=request)

    with (
        mocked_sources([], inspect=seen.append, extra={key_for("GET", s2_url): handler}),
        pytest.raises(SourceError, match="PAPERZ_S2_API_KEY"),
    ):
        await s2.get_paper(Identifier(kind=IdKind.DOI, value="10.1/x"))
    assert len(seen) == 1  # no retry, and never a keyless second attempt (license §5.1)
    assert seen[0].headers["x-api-key"] == "s2-secret"
    assert "s2-secret" not in str(seen[0].url)
    assert "s2-secret" not in cache_key("GET", str(seen[0].url), None)
    await h.aclose()


async def test_s2_supports_all_id_kinds() -> None:
    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2))
    for kind in (IdKind.DOI, IdKind.ARXIV, IdKind.S2, IdKind.PMID, IdKind.PMCID):
        assert s2.supports(Identifier(kind=kind, value="x"))
    await h.aclose()


async def test_request_json_raises_source_error_on_non_json() -> None:
    h = Harness()
    http: SourceHttpClient = h.source_http(SourceName.CROSSREF)
    with (
        mocked_sources(
            [], extra={key_for("GET", CROSSREF_URL): httpx.Response(200, text="<html>nope</html>")}
        ),
        pytest.raises(SourceError, match="invalid JSON"),
    ):
        await http.request_json("GET", CROSSREF_URL)
    await h.aclose()
