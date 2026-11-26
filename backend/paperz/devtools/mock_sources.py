"""Mock sources service (T12a): serve T3's recorded fixtures over HTTP, for dev and E2E.

Run it from ``backend/``:

    python -m paperz.devtools.mock_sources --port 8099 [--delay-ms N]

and point the running app at it with ``PAPERZ_HTTP_MOCK_URL=http://localhost:8099``:
:func:`paperz.core.http.create_http_client` then rewrites every outbound request (all six
source clients *and* PDF downloads) to ``GET {mock}/_/{host}{path}?{query}``, which this
service answers from ``backend/tests/fixtures/<source>/*.json`` — no live network.

Behaviour:

- Fixture matching mirrors ``tests/fixture_support.py``: key = (host, method, path, query
  params minus email/api-key params), read from the raw (still percent-encoded) ASGI path so
  e.g. Crossref's ``%2F`` in DOIs matches the recorded URLs.
- Requests no fixture covers whose path looks like a PDF (``/pdf/``, ``.pdf``, arXiv/PMC/
  Europe PMC render URLs such as ``?pdf=render``) get a small but **valid** generated PDF
  (> 10 KB, ``%PDF-`` header, unique content per URL so sha256 differs), served as
  ``application/pdf`` — enough for T5's download validation and sha256 storage.
- Any other unknown request returns 404 and is logged loudly (and listed at ``GET /misses``),
  so a missing fixture is easy to spot.
- ``--delay-ms N`` adds latency to every response, so queue behaviour is observable in E2E.

This module is a dev tool: it is never imported by the API or the worker.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from paperz.core.http import SENSITIVE_QUERY_PARAMS

logger = logging.getLogger("paperz.devtools.mock_sources")

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
DEFAULT_PORT = 8099

# The mock prefix installed by core.http.MockSourcesTransport: {mock}/_/{host}{path}?{query}
MOCK_PREFIX = "_"

HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# (host, method, raw path, scrubbed query params) — same shape as tests/fixture_support.py.
FixtureKey = tuple[str, str, str, tuple[tuple[str, str], ...]]

# Generated PDFs are padded to comfortably exceed T5's 10 KB minimum.
PDF_MIN_BYTES = 10 * 1024
PDF_PAD_CHARS = 12_000

MAX_MISSES_REMEMBERED = 1_000


def scrub_params(query: str) -> tuple[tuple[str, str], ...]:
    """Query params as a sorted tuple, with email/api-key params dropped (design §13.1)."""
    return tuple(
        sorted(
            (k, v)
            for k, v in parse_qsl(query, keep_blank_values=True)
            if k.lower() not in SENSITIVE_QUERY_PARAMS
        )
    )


def fixture_key(host: str, method: str, raw_path: str, query: str) -> FixtureKey:
    """The match key of one original request (``raw_path`` still percent-encoded)."""
    return (host.lower(), method.upper(), raw_path, scrub_params(query))


def _key_of_envelope(envelope: dict[str, Any]) -> FixtureKey:
    request = envelope["request"]
    parts = urlsplit(request["url"])
    return fixture_key(parts.hostname or "", request["method"], parts.path, parts.query)


def build_fixture_index(fixtures_dir: Path) -> dict[FixtureKey, dict[str, Any]]:
    """Map every recorded fixture envelope to its match key."""
    index: dict[FixtureKey, dict[str, Any]] = {}
    for source_dir in sorted(fixtures_dir.iterdir()):
        if not source_dir.is_dir():
            continue
        for path in sorted(source_dir.glob("*.json")):
            envelope: dict[str, Any] = json.loads(path.read_text())
            key = _key_of_envelope(envelope)
            if key in index:
                logger.warning("duplicate fixture key %s (%s)", key, path.name)
            index[key] = envelope
    return index


def looks_like_pdf(path: str, query: str) -> bool:
    """Whether an unmatched request looks like a PDF download.

    Covers ``/pdf/...`` (arXiv, PMC, publisher ``.../pdf`` endpoints), ``*.pdf`` files, and
    Europe PMC's render URLs (``.../articles/PMC...?pdf=render``).
    """
    lowered = path.lower()
    if lowered.endswith(".pdf") or lowered.endswith("pdf"):
        return True
    if "pdf" in lowered.split("/"):
        return True
    return any(k.lower() == "pdf" for k, _ in parse_qsl(query, keep_blank_values=True))


def _pdf_escape(text: str) -> bytes:
    out = bytearray()
    for char in text:
        if char in "\\()":
            out += b"\\" + char.encode("ascii")
        elif 32 <= ord(char) <= 126:
            out += char.encode("ascii")
        else:
            out += b"?"
    return bytes(out)


def make_mock_pdf(url: str) -> bytes:
    """A small but structurally valid one-page PDF for ``url``.

    Deterministic per URL (sha256 of the URL is embedded in the content and the padding), and
    always larger than :data:`PDF_MIN_BYTES`, so two different URLs yield different files.
    """
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    content = (
        b"BT /F1 10 Tf 40 750 Td 16 TL ("
        + _pdf_escape(f"paperz mock sources PDF - url: {url} - sha256(url): {digest}")
        + b") Tj ET"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    # A comment line pads the file past 10 KB and makes it unique per URL.
    out += b"% mock-pdf " + digest.encode("ascii") + b" " + b"x" * PDF_PAD_CHARS + b"\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    result = bytes(out)
    assert result.startswith(b"%PDF-") and len(result) > PDF_MIN_BYTES
    return result


class DelayMiddleware:
    """Pure-ASGI middleware adding ``delay_s`` of latency before every HTTP response."""

    def __init__(self, app: ASGIApp, *, delay_s: float = 0.0) -> None:
        self.app = app
        self.delay_s = delay_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.delay_s <= 0:
            await self.app(scope, receive, send)
            return

        async def send_with_delay(message: Message) -> None:
            if message["type"] == "http.response.start":
                await asyncio.sleep(self.delay_s)
            await send(message)

        await self.app(scope, receive, send_with_delay)


def create_app(fixtures_dir: Path | None = None, *, delay_ms: float = 0.0) -> FastAPI:
    """Build the mock-sources ASGI app over the fixtures in ``fixtures_dir``.

    ``delay_ms`` is the slow mode: every response is delayed by that many milliseconds.
    """
    index = build_fixture_index(fixtures_dir or DEFAULT_FIXTURES_DIR)
    misses: list[dict[str, Any]] = []
    logger.info("mock sources: %d fixtures loaded", len(index))

    app = FastAPI(title="paperz mock sources", docs_url=None, openapi_url=None, redoc_url=None)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "fixtures": len(index)}

    @app.get("/misses")
    async def get_misses() -> list[dict[str, Any]]:
        """Requests no fixture covered (and that were not PDF-shaped), most recent last."""
        return list(misses)

    @app.delete("/misses")
    async def clear_misses() -> dict[str, Any]:
        misses.clear()
        return {"cleared": True}

    @app.api_route("/{full_path:path}", methods=HTTP_METHODS, include_in_schema=False)
    async def serve(request: Request) -> Response:
        # raw_path keeps the original percent-encoding (e.g. %2F in Crossref DOIs); some ASGI
        # servers include the query string in it, so split it off either way.
        raw = request.scope.get("raw_path", b"").decode("ascii")
        raw_path, _, raw_query = raw.partition("?")
        query = request.scope.get("query_string", b"").decode("ascii") or raw_query

        path = raw_path[1:] if raw_path.startswith("/") else raw_path
        if path.startswith(MOCK_PREFIX + "/"):
            path = path[len(MOCK_PREFIX) + 1 :]
        host, _, rest = path.partition("/")
        original_path = "/" + rest
        key = fixture_key(host, request.method, original_path, query)

        envelope = index.get(key)
        if envelope is not None:
            recorded = envelope["response"]
            headers = (
                {"content-type": recorded["content_type"]} if recorded.get("content_type") else {}
            )
            return Response(
                content=recorded["body"].encode("utf-8"),
                status_code=int(recorded["status"]),
                headers=headers,
            )

        if looks_like_pdf(original_path, query):
            url = f"https://{host}{original_path}" + (f"?{query}" if query else "")
            logger.info("mock sources: generated PDF for %s", url)
            return Response(content=make_mock_pdf(url), media_type="application/pdf")

        miss = {
            "method": request.method,
            "host": host,
            "path": original_path,
            "query": scrub_params(query),
        }
        misses.append(miss)
        if len(misses) > MAX_MISSES_REMEMBERED:
            del misses[: len(misses) - MAX_MISSES_REMEMBERED]
        logger.warning(
            "MOCK MISS (no fixture): %s %s%s%s -> 404; record it with "
            "`python -m paperz.devtools.record_fixtures`",
            request.method,
            host,
            original_path,
            f"?{query}" if query else "",
        )
        return JSONResponse(status_code=404, content={"error": "no fixture", **miss})

    if delay_ms > 0:
        app.add_middleware(DelayMiddleware, delay_s=delay_ms / 1000.0)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"default: {DEFAULT_PORT}")
    parser.add_argument(
        "--delay-ms",
        type=float,
        default=0.0,
        help="slow mode: delay every response by this many milliseconds",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help="fixture directory (default: backend/tests/fixtures)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    app = create_app(args.fixtures, delay_ms=args.delay_ms)
    logger.info(
        "serving mock sources on http://%s:%d (delay %.0f ms)", args.host, args.port, args.delay_ms
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
