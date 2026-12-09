"""Support code for T3's source-client tests: fixture loading, respx wiring, fake clock/sleep.

Not a test module itself (the filename does not start with ``test_``). Fixtures live under
``tests/fixtures/<source>/`` as JSON envelopes written by ``paperz.devtools.record_fixtures``:

    {"request": {"method", "url"},
     "response": {"status", "content_type", "body"},
     "note": "recorded live ..." | "hand-written ..."}

Only directories named after a ``SourceName`` hold envelopes; other directories (e.g. ``grobid/``
with recorded TEI documents) are skipped by ``build_fixture_index``.
"""

import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
from respx.router import MockRouter

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import (
    InMemoryCacheRepo,
    InMemoryCircuitBreakerRepo,
    InMemoryRateLimitRepo,
)
from paperz.contracts.repos import CacheRepo, CircuitBreakerRepo, RateLimitRepo
from paperz.core.http import SourceHttpClient
from paperz.core.ratelimit import CACHE_TTL_S, RATE_LIMITS, RateLimitSpec

FIXTURES_DIR = Path(__file__).parent / "fixtures"
# Recordings and full texts that cannot be redistributed: present in the private repository only
# (tests using them are marked ``private_fixtures`` and skipped when it is absent).
PRIVATE_FIXTURES_DIR = Path(__file__).parent / "fixtures_private"

# Query params that must never influence fixture matching (they carry emails/keys).
SENSITIVE_PARAMS = frozenset({"email", "mailto", "api_key", "apikey", "key", "token"})

RequestInspector = Callable[[httpx.Request], None]


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class SleepRecorder:
    """Records sleeps and advances the fake clock, so rate-limit waits are instant in tests."""

    def __init__(self, clock: FakeClock) -> None:
        self.clock = clock
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)
        self.clock.advance(seconds)


def load_fixture(relpath: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES_DIR / relpath).read_text())
    return data


FixtureKey = tuple[str, str, str, tuple[tuple[str, str], ...]]


def _match_key(request: httpx.Request) -> FixtureKey:
    # raw_path keeps percent-encoding (e.g. %2F in Crossref DOIs), matching urlsplit on the
    # recorded URLs; httpx's url.path would decode it and break matching.
    raw_path = request.url.raw_path.decode("ascii").split("?", 1)[0]
    params = tuple(
        sorted((k, v) for k, v in request.url.params.items() if k.lower() not in SENSITIVE_PARAMS)
    )
    return (request.url.host, request.method, raw_path, params)


def fixture_key_of_envelope(envelope: dict[str, Any]) -> FixtureKey:
    request = envelope["request"]
    parts = urlsplit(request["url"])
    params = tuple(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in SENSITIVE_PARAMS
        )
    )
    return (parts.hostname or "", request["method"].upper(), parts.path, params)


def build_fixture_index(
    sources: list[SourceName] | None = None,
) -> dict[FixtureKey, dict[str, Any]]:
    """Map (host, method, path, scrubbed params) -> fixture envelope, for the given sources.

    Directories under ``tests/fixtures/`` that are not a :class:`SourceName` (e.g. ``grobid/``,
    which holds recorded TEI documents rather than HTTP response envelopes) are skipped.
    """
    index: dict[FixtureKey, dict[str, Any]] = {}
    for source_dir in sorted(FIXTURES_DIR.iterdir()):
        if not source_dir.is_dir():
            continue
        try:
            source_name = SourceName(source_dir.name)
        except ValueError:
            continue  # not a source's fixture directory (e.g. grobid/ TEI recordings)
        if sources is not None and source_name not in sources:
            continue
        for path in sorted(source_dir.glob("*.json")):
            envelope = json.loads(path.read_text())
            index[fixture_key_of_envelope(envelope)] = envelope
    return index


ExtraValue = httpx.Response | Callable[[httpx.Request], httpx.Response]


def key_for(method: str, url: str) -> FixtureKey:
    """The match key of a request to ``url`` (sensitive query params dropped)."""
    parts = urlsplit(url)
    params = tuple(
        sorted(
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k.lower() not in SENSITIVE_PARAMS
        )
    )
    return (parts.hostname or "", method.upper(), parts.path, params)


@contextmanager
def mocked_sources(
    sources: list[SourceName] | None = None,
    *,
    inspect: RequestInspector | None = None,
    extra: Mapping[FixtureKey, ExtraValue] | None = None,
) -> Iterator[MockRouter]:
    """Serve every recorded fixture of ``sources`` through respx (no live network).

    Matching is on (host, method, path, query params minus email/api-key params), so tests may
    configure contact emails and API keys freely; unknown requests get a 404. ``extra`` injects
    additional responses (or callables) for specific keys, taking precedence over fixtures.
    ``inspect`` sees every request (headers, params).
    """
    index = build_fixture_index(sources)
    extras: Mapping[FixtureKey, ExtraValue] = extra or {}
    with MockRouter(assert_all_called=False) as router:

        def handler(request: httpx.Request) -> httpx.Response:
            if inspect is not None:
                inspect(request)
            key = _match_key(request)
            if key in extras:
                entry = extras[key]
                return entry(request) if callable(entry) else entry
            envelope = index.get(key)
            if envelope is None:
                return httpx.Response(404, json={"error": f"no fixture for {request.url}"})
            response = envelope["response"]
            headers = (
                {"content-type": response["content_type"]} if response.get("content_type") else {}
            )
            return httpx.Response(
                response["status"],
                content=response["body"].encode(),
                headers=headers,
                request=request,
            )

        router.route().mock(side_effect=handler)
        yield router


class Harness:
    """One shared httpx client + in-memory repos + fake clock/sleep, for building source clients."""

    def __init__(self, *, rng: Callable[[float, float], float] | None = None) -> None:
        self.clock = FakeClock()
        self.sleep = SleepRecorder(self.clock)
        self.cache: CacheRepo = InMemoryCacheRepo(self.clock)
        self.limiter: RateLimitRepo = InMemoryRateLimitRepo(self.clock)
        self.breaker: CircuitBreakerRepo = InMemoryCircuitBreakerRepo(self.clock)
        self.http = httpx.AsyncClient(base_url="http://test")
        self.trips: list[tuple[SourceName, datetime]] = []
        # Deterministic "full jitter": always the middle of the interval.
        self.rng = rng or (lambda lo, hi: (lo + hi) / 2)

    async def on_trip(self, source: SourceName, until: datetime) -> None:
        self.trips.append((source, until))

    def source_http(
        self,
        source: SourceName,
        *,
        rate: RateLimitSpec | None = None,
        breaker_threshold: int | None = None,
    ) -> SourceHttpClient:
        kwargs: dict[str, Any] = {}
        if breaker_threshold is not None:
            kwargs["breaker_threshold"] = breaker_threshold
        return SourceHttpClient(
            source,
            self.http,
            cache=self.cache,
            rate_limiter=self.limiter,
            breaker=self.breaker,
            rate=rate or RATE_LIMITS[source],
            cache_ttl_s=CACHE_TTL_S[source],
            clock=self.clock,
            sleep=self.sleep,
            rng=self.rng,
            on_trip=self.on_trip,
            **kwargs,
        )

    async def aclose(self) -> None:
        await self.http.aclose()
