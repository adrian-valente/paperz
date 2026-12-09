"""Shared HTTP layer for all external source clients (design §6.2, §13.1-§13.2).

Every request from ``paperz.sources`` goes through :class:`SourceHttpClient`, which layers four
mechanisms on top of a plain ``httpx.AsyncClient``:

1. **Response cache** (``CacheRepo``): GET (and batched POST) responses are stored keyed by
   method + URL + body hash. Keys never contain secrets: query parameters that carry an email
   or API key are replaced by a placeholder before hashing, and headers are never part of the
   key (the S2 key travels in the ``x-api-key`` header, design §13.1).
2. **Rate limiting** (``RateLimitRepo``): one token bucket per source, shared by all processes.
   Cache hits do not consume tokens — no request leaves the process.
3. **Retries**: 429/5xx/timeouts are retried with exponential backoff and full jitter
   (base 1 s, x2, capped at 5 min, max 6 attempts). A ``Retry-After`` header is honoured when it
   asks for a longer wait than the computed backoff.
4. **Circuit breaker** (``CircuitBreakerRepo``): after 5 consecutive 429/5xx responses the
   breaker trips and all calls to that source raise :class:`SourceUnavailable` for 10 minutes
   (shared across processes), so the pipeline waits instead of hammering the source. A 404 or
   any other 4xx is a definitive answer, not a failure, and resets the counter.
5. **Usage** (``SourceUsageRecorder``, sprint 5 S2): every HTTP attempt, cache hit and breaker
   rejection is counted per UTC day, source and outcome (``source_usage_daily``), with the
   attempt's wall time. Counts only, never a URL, key or body; a failing recorder is logged and
   ignored, so it can never fail a request.

**S2 throttling vs. outages (T26).** S2's key answers ~55-60% of requests with 429 *at any pace*
(live run, 2026-11-27). Those 429s still count towards the circuit breaker, but S2's *default*
threshold is raised to :data:`S2_BREAKER_FAILURE_THRESHOLD`: at a 55% 429 rate, 5 consecutive 429s
occur by chance every few requests and kept the breaker tripping even though the source was up,
while 20 consecutive failures need a sustained outage (P(20 straight 429s at 55% ≈ 6e-6).
Throttling itself is handled by the AIMD rate adaptation (see :mod:`paperz.core.ratelimit`) plus
the usual backoff; repeated hard failures (5xx, timeouts) still open the breaker. The configured
rate remains the ceiling the bucket never exceeds (license §5.1, design §13.1); there is never a
fallback to unauthenticated requests.

The repos are the frozen contracts from ``paperz.contracts.repos``; the Postgres-backed
implementations land with T1, tests use the in-memory fakes.
"""

import asyncio
import hashlib
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CachedResponse, CacheRepo, CircuitBreakerRepo, RateLimitRepo
from paperz.contracts.sources import SourceError, SourceUnavailable
from paperz.core.ratelimit import (
    ADAPTIVE_RATE_SOURCES,
    AdaptiveRateLimitRepo,
    RateLimitSpec,
    acquire_token,
)
from paperz.core.settings import Settings
from paperz.core.source_usage import SourceOutcome, SourceUsageRecorder, outcome_for_status

logger = logging.getLogger(__name__)

USER_AGENT_APP = "paperz/0.1.0"
DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)

# Retry policy (design §6.2): base 1 s, x2 per attempt, capped at 5 min, max 6 attempts.
MAX_ATTEMPTS = 6
BASE_DELAY_S = 1.0
MAX_DELAY_S = 300.0

# Circuit breaker (design §6.2): 5 consecutive 429/5xx responses open the breaker for 10 min.
BREAKER_FAILURE_THRESHOLD = 5
BREAKER_OPEN_S = 600.0

#: S2's default breaker threshold (T26). The key observes a ~55-60% 429 rate at any pace (live
#: run, 2026-11-27): with the plain threshold of 5, five consecutive 429s happen by chance every
#: few requests and kept the breaker tripping although the source was up. 20 consecutive failures
#: need a sustained outage (P(20 straight 429s at 55% ≈ 6e-6), so throttling no longer opens the
#: breaker — AIMD + backoff handle it — while repeated hard failures (5xx, timeouts) still do.
S2_BREAKER_FAILURE_THRESHOLD = 20


def default_breaker_threshold(source: SourceName) -> int:
    """The circuit-breaker failure threshold used when the caller does not pass one explicitly:
    :data:`S2_BREAKER_FAILURE_THRESHOLD` for S2 (see T26 note above), the plain
    :data:`BREAKER_FAILURE_THRESHOLD` for every other source."""
    return S2_BREAKER_FAILURE_THRESHOLD if source == SourceName.S2 else BREAKER_FAILURE_THRESHOLD


# Query parameters that must never reach a cache key, a fixture or a log line (design §13.1).
SENSITIVE_QUERY_PARAMS = frozenset({"email", "mailto", "api_key", "apikey", "key", "token"})

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Rng = Callable[[float, float], float]
OnTrip = Callable[[SourceName, datetime], Awaitable[None]]
OnFetch = Callable[[str, str, httpx.Response], None]
#: A monotonic clock in seconds (``time.perf_counter``), for the latency of each attempt.
Timer = Callable[[], float]


def utcnow() -> datetime:
    return datetime.now(UTC)


def user_agent(settings: Settings) -> str:
    """User-Agent sent to every source. Includes the contact email when configured, which puts
    Crossref in the polite pool and satisfies NCBI/Unpaywall (design §13.2)."""
    if settings.contact_email:
        return f"{USER_AGENT_APP} (mailto:{settings.contact_email})"
    return USER_AGENT_APP


def create_http_client(
    settings: Settings, *, timeout: httpx.Timeout = DEFAULT_TIMEOUT
) -> httpx.AsyncClient:
    """The one shared ``httpx.AsyncClient`` factory for all sources.

    Dev/E2E only: when ``settings.http_mock_url`` is set (``PAPERZ_HTTP_MOCK_URL``), every
    outbound request is rewritten to the T12a mock-sources service via
    :class:`MockSourcesTransport`, so source clients and PDF downloads alike are served from
    the recorded fixtures instead of the live network.
    """
    transport: httpx.AsyncBaseTransport | None = None
    if settings.http_mock_url:
        transport = MockSourcesTransport(settings.http_mock_url)
    return httpx.AsyncClient(
        headers={"User-Agent": user_agent(settings), "Accept": "*/*"},
        timeout=timeout,
        follow_redirects=True,
        transport=transport,
    )


class MockSourcesTransport(httpx.AsyncBaseTransport):
    """Dev/E2E transport (T12a): rewrite every request to the mock-sources service.

    ``GET https://api.crossref.org/works/10.1038%2Fnature09634?mailto=a@b.c`` becomes
    ``GET {mock_url}/_/api.crossref.org/works/10.1038%2Fnature09634?mailto=a@b.c`` — the
    original host is carried as the first path segment and the original path (percent-encoding
    preserved, via ``URL.raw_path``) plus query follow. ``paperz.devtools.mock_sources`` serves
    that shape.
    """

    def __init__(self, mock_url: str, *, inner: httpx.AsyncBaseTransport | None = None) -> None:
        self._mock_url = mock_url.rstrip("/")
        self._inner = inner if inner is not None else httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        # raw_path is the encoded path *including* the query string, so this carries both.
        target = f"{self._mock_url}/_/{url.host}{url.raw_path.decode('ascii')}"
        request.url = httpx.URL(target)
        request.headers["Host"] = request.url.netloc.decode("ascii")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def scrub_url(url: str) -> str:
    """Return ``url`` with sensitive query parameters replaced, safe for cache keys and logs."""
    parts = urlsplit(url)
    params = [
        (k, "[redacted]") if k.lower() in SENSITIVE_QUERY_PARAMS else (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def cache_key(method: str, url: str, body: bytes | None) -> str:
    """Cache key: sha256 of method + scrubbed full URL (query included) + request body
    (design §6.2, §13.1)."""
    h = hashlib.sha256()
    h.update(method.upper().encode())
    h.update(b"\n")
    h.update(scrub_url(url).encode())
    h.update(b"\n")
    h.update(body or b"")
    return h.hexdigest()


def backoff_delay(attempt: int, rng: Rng = random.uniform) -> float:
    """Exponential backoff with full jitter for ``attempt`` (1-based).

    The nominal delay is ``min(MAX_DELAY_S, BASE_DELAY_S * 2**(attempt-1))``; full jitter draws
    uniformly from ``[0, nominal]`` (AWS "Exponential Backoff And Jitter").
    """
    nominal = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1))
    return rng(0.0, nominal)


def parse_retry_after(value: str | None, now: datetime) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP date) into seconds from ``now``."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - now).total_seconds())


def _response_from_cache(cached: CachedResponse, request: httpx.Request) -> httpx.Response:
    headers = {"content-type": cached.content_type} if cached.content_type else {}
    return httpx.Response(
        status_code=cached.status,
        headers=headers,
        content=cached.body.encode(),
        request=request,
    )


class SourceHttpClient:
    """HTTP client for one source, with cache, rate limit, retries and circuit breaker.

    All collaborators are injected, so tests run it against ``respx`` with the in-memory repo
    fakes, a fake clock and a recording sleep — no live network, no real waiting.
    """

    def __init__(
        self,
        source: SourceName,
        client: httpx.AsyncClient,
        *,
        cache: CacheRepo,
        rate_limiter: RateLimitRepo,
        breaker: CircuitBreakerRepo,
        rate: RateLimitSpec,
        cache_ttl_s: float,
        clock: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        rng: Rng = random.uniform,
        on_trip: OnTrip | None = None,
        on_fetch: OnFetch | None = None,
        breaker_threshold: int | None = None,
        breaker_open_s: float = BREAKER_OPEN_S,
        usage: SourceUsageRecorder | None = None,
        timer: Timer = time.perf_counter,
    ) -> None:
        self.source = source
        self._client = client
        self._cache = cache
        self._rate_limiter = rate_limiter
        self._breaker = breaker
        self._rate = rate
        self._cache_ttl_s = cache_ttl_s
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self._on_trip = on_trip
        self._on_fetch = on_fetch
        # None = the source's default (S2's is higher, see S2_BREAKER_FAILURE_THRESHOLD).
        self._breaker_threshold = (
            breaker_threshold
            if breaker_threshold is not None
            else default_breaker_threshold(source)
        )
        self._breaker_open_s = breaker_open_s
        self._usage = usage
        self._timer = timer

    async def _record(self, outcome: SourceOutcome, *, elapsed_ms: int = 0, count: int = 1) -> None:
        """Count ``count`` events of ``outcome`` for this source on today's UTC day. Never raises:
        a recording failure is logged (without the exception's text, which could quote a
        statement) and the request goes on."""
        if self._usage is None:
            return
        now = self._clock()
        try:
            await self._usage.record(
                self.source.value,
                outcome,
                # A naive clock reads as UTC, like the timestamps elsewhere in this layer.
                day=(now if now.tzinfo is None else now.astimezone(UTC)).date(),
                elapsed_ms=elapsed_ms,
                count=count,
            )
        except Exception as exc:  # recording must never break a request
            logger.warning(
                "usage of %s not recorded (%s): %s",
                self.source.value,
                outcome.value,
                type(exc).__name__,
            )

    async def record_cache_hit(self, count: int = 1) -> None:
        """Count ``count`` requests a client-level cache answered instead of this client (S2's
        per-identifier cache); the response cache inside :meth:`request` counts its own."""
        if count > 0:
            await self._record(SourceOutcome.CACHE_HIT, count=count)

    async def _note_rate_outcome(self, *, throttled: bool) -> None:
        """Feed one response outcome to the AIMD rate adaptation, when the source has one and
        the repo implements :class:`AdaptiveRateLimitRepo` (the Postgres repo does; the in-memory
        fakes do not, and are skipped). The configured ``rate`` stays the ceiling: the repo
        clamps the stored rate into ``[floor, rate.rate_per_s]`` (license §5.1, design §13.1)."""
        if self.source not in ADAPTIVE_RATE_SOURCES:
            return
        if not isinstance(self._rate_limiter, AdaptiveRateLimitRepo):
            return
        await self._rate_limiter.adjust_rate(
            self.source, max_rate_per_s=self._rate.rate_per_s, throttled=throttled
        )

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        cacheable: bool = True,
        ttl_s: float | None = None,
    ) -> httpx.Response:
        """Perform one logical request, applying cache, rate limit, retry and breaker.

        Returns the (possibly cached) response; 4xx responses other than 429 are returned as-is
        for the caller to interpret (404 = not found). Raises :class:`SourceUnavailable` when the
        circuit breaker is open or retries are exhausted — the pipeline must wait, not fail.
        """
        body = None
        if json_body is not None:
            body = json.dumps(json_body, sort_keys=True, separators=(",", ":")).encode()
        # The cache key covers method + full URL (query included, secrets scrubbed) + body.
        full_url = str(httpx.URL(url, params=params)) if params else url
        key = cache_key(method, full_url, body) if cacheable else None

        if key is not None:
            cached = await self._cache.get(key)
            if cached is not None:
                await self._record(SourceOutcome.CACHE_HIT)
                request = httpx.Request(method, url, params=params)
                return _response_from_cache(cached, request)

        until = await self._breaker.open_until(self.source)
        if until is not None:
            await self._record(SourceOutcome.BREAKER_OPEN)
            retry_after_s = max(0.0, (until - self._clock()).total_seconds())
            raise SourceUnavailable(self.source, retry_after_s)

        await acquire_token(self._rate_limiter, self.source, self._rate, sleep=self._sleep)

        last_error: str = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            request = self._client.build_request(
                method, url, params=params, json=json_body, headers=headers
            )
            started = self._timer()
            try:
                response = await self._client.send(request)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                response = None
            elapsed_ms = max(0, round((self._timer() - started) * 1000))
            await self._record(
                outcome_for_status(response.status_code)
                if response is not None
                else SourceOutcome.NETWORK_ERROR,
                elapsed_ms=elapsed_ms,
            )
            if response is not None:
                if self._on_fetch is not None:
                    self._on_fetch(method, str(request.url), response)
                if 200 <= response.status_code < 300:
                    await self._breaker.record_success(self.source)
                    await self._note_rate_outcome(throttled=False)
                    if key is not None and response.status_code == 200:
                        await self._cache.set(
                            key,
                            CachedResponse(
                                status=response.status_code,
                                body=response.text,
                                content_type=response.headers.get("content-type"),
                                fetched_at=self._clock(),
                            ),
                            ttl_s=ttl_s if ttl_s is not None else self._cache_ttl_s,
                        )
                    return response
                if response.status_code == 404 or (
                    400 <= response.status_code < 500 and response.status_code != 429
                ):
                    # Definitive answer (not found, bad request, ...): not a source failure.
                    await self._breaker.record_success(self.source)
                    return response
                last_error = f"HTTP {response.status_code}"
                # 429 or 5xx: count towards the circuit breaker (S2's default threshold is
                # higher — see S2_BREAKER_FAILURE_THRESHOLD) and, for adaptive sources, feed
                # the AIMD rate adaptation (T26).
                failures = await self._breaker.record_failure(self.source)
                if failures >= self._breaker_threshold:
                    until = self._clock() + timedelta(seconds=self._breaker_open_s)
                    await self._breaker.trip(self.source, until)
                    if self._on_trip is not None:
                        await self._on_trip(self.source, until)
                    raise SourceUnavailable(self.source, self._breaker_open_s, last_error) from None
                if response.status_code == 429:
                    await self._note_rate_outcome(throttled=True)
                retry_after = parse_retry_after(response.headers.get("retry-after"), self._clock())
            else:
                retry_after = None

            if attempt == MAX_ATTEMPTS:
                break
            computed = backoff_delay(attempt, self._rng)
            delay = computed
            if retry_after is not None and retry_after > computed:
                delay = retry_after
            await self._sleep(delay)

        raise SourceUnavailable(
            self.source,
            MAX_DELAY_S,
            f"retries exhausted after {MAX_ATTEMPTS} attempts ({last_error})",
        )

    async def request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """``request`` + JSON parsing; raises ``SourceError`` on a non-JSON 2xx body."""
        response = await self.request(
            method, url, params=params, json_body=json_body, headers=headers
        )
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(
                self.source, f"{method} {scrub_url(url)}: invalid JSON ({exc})"
            ) from exc
