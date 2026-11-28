"""Async GROBID client (design §6.4 step 1; ``contracts.parsing.GrobidClient``).

GROBID is an internal service, not one of the public sources, so this client deliberately does
**not** go through :mod:`paperz.core.http` (no source cache/rate-limit/breaker, no mock-sources
rewriting): a plain ``httpx.AsyncClient`` against ``get_settings().grobid_url``.

:class:`GrobidHttpClient` implements :class:`~paperz.contracts.parsing.GrobidClient`:

- ``POST {base}/api/processFulltextDocument`` as multipart form: the PDF in the ``input`` file
  field, plus ``consolidateHeader=0``, ``consolidateCitations=0`` (paperz resolves references
  itself, T20), ``segmentSentences=1`` and the ``teiCoordinates`` field repeated for ``s``,
  ``ref`` and ``head`` (page numbers).
- The GROBID version comes from ``GET {base}/api/version`` and is cached on the instance.
- Timeouts are generous (large PDFs take 30+ s to parse): 180 s read, 10 s connect.
- Error mapping: 503 (GROBID busy), 429, 502/504, connection errors and timeouts are retried a
  few times with exponential backoff and full jitter (honouring ``Retry-After`` when it asks for
  more, capped at :data:`MAX_RETRY_AFTER_S`); after the attempts are exhausted the client raises
  :class:`~paperz.contracts.parsing.GrobidUnavailable` — a ``ServiceUnavailable``, so the queue
  runner defers the item instead of consuming an attempt. Any 4xx other than 429 is a definitive
  "this input is bad" answer: :class:`~paperz.contracts.parsing.GrobidRejected`, permanent, no
  retry. **HTTP 500** is special-cased: it is retried a couple of times in-client with backoff
  (a transient 500, e.g. GROBID OOM on a large valid PDF, must not fail the item), and if it
  persists the client raises :class:`GrobidServerError` — a *plain* error, deliberately neither
  ``GrobidUnavailable`` (the runner defers that forever without consuming an attempt, so a
  corrupt PDF would never fail) nor ``GrobidRejected`` — unless the response body indicates bad
  input (GROBID's ``BAD_INPUT_DATA`` / "cannot be processed" messages), in which case it is
  ``GrobidRejected`` right away. A plain error gets the runner's normal attempts + backoff.
  A 200 with a non-XML body is likewise ``GrobidRejected``.

All collaborators (HTTP client, sleep, rng, clock) are injectable, so tests run against ``respx``
with a recording sleep — no live GROBID, no real waiting.
"""

import asyncio
import json
import random
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from paperz.contracts.parsing import GrobidRejected, GrobidResult, GrobidUnavailable
from paperz.core.http import parse_retry_after
from paperz.core.settings import Settings, get_settings

__all__ = ["PROCESS_TIMEOUT", "GrobidHttpClient", "GrobidServerError", "build_grobid_client"]

# Large PDFs take 30+ s to parse; be generous on read, quick on connect.
PROCESS_TIMEOUT = httpx.Timeout(180.0, connect=10.0)

# Retry policy for transient failures (GROBID busy / down): a few attempts, exponential backoff
# with full jitter, capped. Distinct from the source-client policy in core.http on purpose:
# GROBID is single-instance and internal, so waits stay short.
MAX_ATTEMPTS = 4
BASE_DELAY_S = 2.0
MAX_DELAY_S = 60.0
# The queue needs a concrete wait hint when the service is down for good.
MIN_RETRY_AFTER_S = 30.0

# Statuses that mean "GROBID is alive but busy/unreachable right now": retried, then
# GrobidUnavailable. Any other 4xx (400, 413, 415, ...) is a definitive "this input is bad"
# answer: GrobidRejected. HTTP 500 is handled separately (see GrobidServerError).
RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})

# HTTP 500: retried a couple of times in-client, then GrobidServerError — unless the body says
# the input itself is bad (GROBID's BAD_INPUT_DATA / "cannot be processed" style messages),
# which is a GrobidRejected immediately.
MAX_500_RETRIES = 2
BAD_INPUT_BODY_RE = re.compile(
    r"BAD_INPUT_DATA|cannot(?:\s+be)?\s+processed|cannot\s+process|invalid\s+pdf|not\s+a\s+valid\s+pdf"
    r"|no\s+pdf|empty\s+(?:pdf|document)|corrupt|unsupported\s+(?:file|format)",
    re.IGNORECASE,
)

# Retry-After is honoured for the in-client sleep, but capped: an internal service should not
# make the worker wait an hour between attempts.
MAX_RETRY_AFTER_S = 300.0

USER_AGENT = "paperz/0.1.0"

Sleep = Callable[[float], Awaitable[None]]
Rng = Callable[[float, float], float]
Clock = Callable[[], datetime]


def utcnow() -> datetime:
    return datetime.now(UTC)


class GrobidServerError(Exception):
    """GROBID keeps answering HTTP 500 with a body that does not indicate bad input (e.g. a
    transient OOM on a large valid PDF). Deliberately a plain error — NOT
    ``GrobidUnavailable`` (the runner would defer forever without consuming an attempt) and NOT
    ``GrobidRejected`` (the input may be fine) — so the queue runner applies its normal
    attempts + backoff and the item fails only after those are exhausted."""


def _backoff_delay(attempt: int, rng: Rng) -> float:
    """Exponential backoff with full jitter for ``attempt`` (1-based), capped at MAX_DELAY_S."""
    nominal = min(MAX_DELAY_S, BASE_DELAY_S * 2 ** (attempt - 1))
    return rng(0.0, nominal)


def _parse_version_body(body: str) -> str | None:
    """Parse the ``GET /api/version`` body: GROBID 0.9.x answers JSON
    (``{"version":"0.9.1","revision":"0.9.1"}``), older versions plain text (``0.9.1``)."""
    text = body.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return text  # plain-text version
    if isinstance(data, dict):
        version = data.get("version") or data.get("revision")
        return str(version) if version else None
    if isinstance(data, str):
        return data
    return None


class GrobidHttpClient:
    """HTTP implementation of :class:`~paperz.contracts.parsing.GrobidClient`."""

    def __init__(
        self,
        base_url: str,
        *,
        client: httpx.AsyncClient | None = None,
        timeout: httpx.Timeout = PROCESS_TIMEOUT,
        max_attempts: int = MAX_ATTEMPTS,
        sleep: Sleep = asyncio.sleep,
        rng: Rng = random.uniform,
        clock: Clock = utcnow,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT, "Accept": "application/xml, text/xml, */*"},
            timeout=timeout,
            follow_redirects=True,
        )
        self._owns_client = client is None
        self._max_attempts = max_attempts
        self._sleep = sleep
        self._rng = rng
        self._clock = clock
        self._version: str | None = None
        self._version_fetched = False

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def _request_with_retries(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
    ) -> httpx.Response:
        """One logical request with the GROBID retry policy.

        Retries 429/502/503/504 and transport errors/timeouts; raises ``GrobidRejected`` on any
        other non-2xx and ``GrobidUnavailable`` when the attempts are exhausted.
        """
        url = f"{self.base_url}{path}"
        last_error = ""
        retry_after: float | None = None
        server_errors = 0
        for attempt in range(1, self._max_attempts + 1):
            request = self._client.build_request(method, url, data=data, files=files)
            response: httpx.Response | None = None
            try:
                response = await self._client.send(request)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            if response is not None:
                if 200 <= response.status_code < 300:
                    return response
                if response.status_code == 500:
                    if BAD_INPUT_BODY_RE.search(response.text):
                        raise GrobidRejected(
                            f"GROBID rejected {method} {path} with HTTP 500 (bad input): "
                            f"{response.text[:300]}"
                        ) from None
                    server_errors += 1
                    if server_errors > MAX_500_RETRIES:
                        raise GrobidServerError(
                            f"GROBID {method} {path} keeps failing with HTTP 500: "
                            f"{response.text[:300]}"
                        ) from None
                    last_error = "HTTP 500"
                    retry_after = parse_retry_after(
                        response.headers.get("retry-after"), self._clock()
                    )
                elif response.status_code in RETRYABLE_STATUSES:
                    last_error = f"HTTP {response.status_code}"
                    retry_after = parse_retry_after(
                        response.headers.get("retry-after"), self._clock()
                    )
                else:
                    raise GrobidRejected(
                        f"GROBID rejected {method} {path} with HTTP {response.status_code}: "
                        f"{response.text[:300]}"
                    ) from None
            if attempt == self._max_attempts:
                break
            delay = _backoff_delay(attempt, self._rng)
            if retry_after is not None and retry_after > delay:
                delay = retry_after
            await self._sleep(min(delay, MAX_RETRY_AFTER_S))
        next_delay = _backoff_delay(self._max_attempts, self._rng)
        retry_after_s = min(
            max(MIN_RETRY_AFTER_S, retry_after or 0.0, next_delay), MAX_RETRY_AFTER_S
        )
        raise GrobidUnavailable(
            retry_after_s,
            f"GROBID {method} {path} failed after {self._max_attempts} attempts ({last_error})",
        )

    async def _get_version(self) -> str | None:
        """``GET /api/version``, cached; ``None`` if this GROBID does not expose it (4xx)."""
        if self._version_fetched:
            return self._version
        self._version_fetched = True
        try:
            response = await self._request_with_retries("GET", "/api/version")
        except (GrobidRejected, GrobidServerError):
            return None  # this GROBID does not expose a usable version: not fatal
        self._version = _parse_version_body(response.text)
        return self._version

    async def process_fulltext(self, pdf: bytes) -> GrobidResult:
        """Parse ``pdf`` with ``processFulltextDocument`` and return the raw TEI.

        Raises :class:`GrobidUnavailable` (transient: the queue defers) or
        :class:`GrobidRejected` (this file cannot be parsed: the queue fails the item).
        """
        version = await self._get_version()
        # httpx renders a Mapping value that is a list as repeated form fields, which is how
        # GROBID expects the repeated teiCoordinates parameter.
        data: dict[str, Any] = {
            "consolidateHeader": "0",
            "consolidateCitations": "0",
            "segmentSentences": "1",
            "teiCoordinates": ["s", "ref", "head"],
        }
        files = {"input": ("paper.pdf", pdf, "application/pdf")}
        response = await self._request_with_retries(
            "POST", "/api/processFulltextDocument", data=data, files=files
        )
        tei = response.text
        if tei.lstrip()[:1] != "<":
            raise GrobidRejected(
                f"GROBID returned a non-XML body for processFulltextDocument: {tei[:300]!r}"
            )
        return GrobidResult(tei=tei, grobid_version=version)


def build_grobid_client(settings: Settings | None = None) -> GrobidHttpClient:
    """The production client: base URL from ``settings.grobid_url`` (``PAPERZ_GROBID_URL``)."""
    settings = settings if settings is not None else get_settings()
    return GrobidHttpClient(settings.grobid_url)
