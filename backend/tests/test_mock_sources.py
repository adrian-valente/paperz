"""Tests for the mock-sources service and the ``PAPERZ_HTTP_MOCK_URL`` wiring.

The app itself is exercised in-process through ``httpx.ASGITransport``; the acceptance test
runs it on a real uvicorn bound to an ephemeral port and points every source client at it
through :func:`paperz.core.http.create_http_client`, asserting each client returns exactly the
same ``SourcePaper``/``SourceRef`` list as the source clients' ``respx``-fixture tests.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
import uvicorn

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind
from paperz.core.http import MockSourcesTransport, create_http_client
from paperz.core.settings import Settings
from paperz.devtools.mock_sources import (
    DEFAULT_FIXTURES_DIR,
    build_fixture_index,
    create_app,
    looks_like_pdf,
    make_mock_pdf,
)
from paperz.sources.arxiv import ArxivClient
from paperz.sources.biorxiv import BiorxivClient
from paperz.sources.crossref import CrossrefClient
from paperz.sources.pubmed import PubMedClient
from paperz.sources.semantic_scholar import SemanticScholarClient
from paperz.sources.unpaywall import UnpaywallClient
from tests.fixture_support import Harness, mocked_sources

# The six fixture papers of paperz.devtools.record_fixtures.
ATTENTION = Identifier(kind=IdKind.ARXIV, value="1706.03762")
THERMOMETRY = Identifier(kind=IdKind.ARXIV, value="1304.1068")
BERT = Identifier(kind=IdKind.ARXIV, value="1810.04805")
NATURE12373 = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
PAYWALLED = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")
BIORXIV = Identifier(kind=IdKind.DOI, value="10.1101/2020.04.28.066217")
PMID = Identifier(kind=IdKind.PMID, value="32142651")
PMCID = Identifier(kind=IdKind.PMCID, value="PMC7102627")

CONTACT_EMAIL = "dev@example.com"


@asynccontextmanager
async def asgi_client(app: Any) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.test") as client:
        yield client


@asynccontextmanager
async def mock_server(**kwargs: Any) -> AsyncIterator[str]:
    """Run the mock-sources app on a real uvicorn bound to an ephemeral port."""
    config = uvicorn.Config(create_app(**kwargs), host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.02)
        assert server.started, "mock server did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


def make_clients(h: Harness) -> SimpleNamespace:
    """The six source clients on one harness, wired like ``paperz.sources.build_sources``."""
    return SimpleNamespace(
        s2=SemanticScholarClient(h.source_http(SourceName.S2)),
        crossref=CrossrefClient(h.source_http(SourceName.CROSSREF), contact_email=CONTACT_EMAIL),
        arxiv=ArxivClient(h.source_http(SourceName.ARXIV)),
        biorxiv=BiorxivClient(h.source_http(SourceName.BIORXIV)),
        pubmed=PubMedClient(h.source_http(SourceName.PUBMED), email=CONTACT_EMAIL),
        unpaywall=UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email=CONTACT_EMAIL),
    )


def find_envelope(host: str, method: str, needle: str, *, exclude: str = "") -> dict[str, Any]:
    """The recorded fixture envelope whose (host, method, path) matches the given needle."""
    for key, envelope in build_fixture_index(DEFAULT_FIXTURES_DIR).items():
        if (
            key[0] == host
            and key[1] == method
            and needle in key[2]
            and (not exclude or exclude not in key[2])
        ):
            return envelope
    raise AssertionError(f"no fixture for {method} {host} *{needle}*")


# --- the ASGI app, in-process -------------------------------------------------


async def test_healthz_reports_fixture_count() -> None:
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["fixtures"] == len(build_fixture_index(DEFAULT_FIXTURES_DIR)) > 0


async def test_serves_recorded_fixture_verbatim() -> None:
    envelope = find_envelope(
        "api.semanticscholar.org", "GET", "arXiv:1706.03762", exclude="references"
    )
    parts = urlsplit(envelope["request"]["url"])
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get(f"/_/{parts.hostname}{parts.path}?{parts.query}")
    assert response.status_code == envelope["response"]["status"]
    assert response.text == envelope["response"]["body"]
    assert response.headers["content-type"] == envelope["response"]["content_type"]


async def test_sensitive_query_params_are_ignored_when_matching() -> None:
    # The recorded unpaywall URL carries email=[redacted]; a real email must still match.
    envelope = find_envelope("api.unpaywall.org", "GET", "nature12373")
    parts = urlsplit(envelope["request"]["url"])
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get(
            f"/_/{parts.hostname}{parts.path}?email={CONTACT_EMAIL}&api_key=secret"
        )
    assert response.status_code == 200
    assert response.text == envelope["response"]["body"]


async def test_post_batch_fixture_is_served() -> None:
    envelope = find_envelope("api.semanticscholar.org", "POST", "batch")
    parts = urlsplit(envelope["request"]["url"])
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.post(
            f"/_/{parts.hostname}{parts.path}?{parts.query}",
            json={"ids": ["DOI:10.1038/nature12373", "arXiv:1706.03762"]},
        )
    assert response.status_code == 200
    assert response.json() == json.loads(envelope["response"]["body"])


async def test_percent_encoded_path_is_matched_raw() -> None:
    # Crossref DOIs contain %2F; the mock must match on the encoded path, not the decoded one.
    envelope = find_envelope("api.crossref.org", "GET", "nature12373")
    parts = urlsplit(envelope["request"]["url"])
    assert "%2F" in parts.path
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get(f"/_/{parts.hostname}{parts.path}?{parts.query}")
    assert response.status_code == 200
    assert response.text == envelope["response"]["body"]


async def test_unknown_request_is_404_logged_and_listed(caplog: pytest.LogCaptureFixture) -> None:
    app = create_app()
    async with asgi_client(app) as client:
        with caplog.at_level(logging.WARNING, logger="paperz.devtools.mock_sources"):
            response = await client.get(
                "/_/api.semanticscholar.org/graph/v1/paper/DOI:10.9999/missing?fields=title"
            )
        assert response.status_code == 404
        assert response.json()["error"] == "no fixture"
        misses = await client.get("/misses")
    assert misses.status_code == 200
    assert misses.json() == [
        {
            "method": "GET",
            "host": "api.semanticscholar.org",
            "path": "/graph/v1/paper/DOI:10.9999/missing",
            "query": [["fields", "title"]],
        }
    ]
    assert any("MOCK MISS" in record.message for record in caplog.records)


async def test_misses_can_be_cleared() -> None:
    app = create_app()
    async with asgi_client(app) as client:
        await client.get("/_/example.com/nope")
        assert len((await client.get("/misses")).json()) == 1
        assert (await client.delete("/misses")).json() == {"cleared": True}
        assert (await client.get("/misses")).json() == []


# --- generated PDFs -------------------------------------------------------------


def test_make_mock_pdf_is_valid_sized_and_unique() -> None:
    pdf_a = make_mock_pdf("https://arxiv.org/pdf/1706.03762")
    pdf_b = make_mock_pdf("https://arxiv.org/pdf/1304.1068")
    for pdf in (pdf_a, pdf_b):
        assert pdf.startswith(b"%PDF-")
        assert len(pdf) > 10 * 1024
        assert b"%%EOF" in pdf
        # The startxref offset must point at the xref table, whose entries in turn point at
        # the "N 0 obj" markers.
        startxref = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
        assert pdf[startxref : startxref + 4] == b"xref"
        xref_section = pdf[startxref:].split(b"\n")
        count = int(xref_section[1].split()[1])
        for entry in xref_section[2 : 2 + count]:
            offset, _, flag = entry.split()
            if flag == b"n":
                assert pdf[int(offset) : int(offset) + 7].endswith(b"0 obj")
    assert hashlib.sha256(pdf_a).hexdigest() != hashlib.sha256(pdf_b).hexdigest()
    assert hashlib.sha256(make_mock_pdf("https://arxiv.org/pdf/1706.03762")).hexdigest() == (
        hashlib.sha256(pdf_a).hexdigest()
    )


@pytest.mark.parametrize(
    "path,query",
    [
        ("/pdf/1706.03762", ""),
        ("/pdf/1706.03762v2", ""),
        ("/pmc/articles/PMC7102627/pdf/pmc7102627.pdf", ""),
        ("/articles/PMC7102627", "pdf=render"),
        ("/article/S0092867420302294/pdf", ""),
        ("/rest/PMC7102627/fullTextPDF", ""),
    ],
)
def test_looks_like_pdf(path: str, query: str) -> None:
    assert looks_like_pdf(path, query)


@pytest.mark.parametrize(
    "path,query",
    [
        ("/graph/v1/paper/batch", "fields=title"),
        ("/works/10.1038%2Fnature12373", "mailto=a@b.c"),
        ("/api/query", "id_list=1706.03762"),
    ],
)
def test_looks_like_pdf_rejects_metadata_paths(path: str, query: str) -> None:
    assert not looks_like_pdf(path, query)


async def test_pdf_shaped_requests_get_a_generated_pdf() -> None:
    app = create_app()
    async with asgi_client(app) as client:
        r1 = await client.get("/_/arxiv.org/pdf/1706.03762")
        r2 = await client.get("/_/europepmc.org/articles/PMC7102627?pdf=render")
        r3 = await client.get("/_/www.ncbi.nlm.nih.gov/pmc/articles/PMC7102627/pdf/x.pdf")
        for response in (r1, r2, r3):
            assert response.status_code == 200
            assert response.headers["content-type"] == "application/pdf"
            assert response.content.startswith(b"%PDF-")
            assert len(response.content) > 10 * 1024
        digests = {hashlib.sha256(r.content).hexdigest() for r in (r1, r2, r3)}
        assert len(digests) == 3
        # PDF-shaped misses must not pollute /misses.
        assert (await client.get("/misses")).json() == []


# --- slow mode -------------------------------------------------------------------


async def test_delay_ms_slows_every_response() -> None:
    app = create_app(delay_ms=150)
    async with asgi_client(app) as client:
        started = time.monotonic()
        await client.get("/healthz")
        assert time.monotonic() - started >= 0.15


# --- the PAPERZ_HTTP_MOCK_URL wiring (core.http) ---------------------------------


async def test_mock_transport_rewrites_to_mock_url() -> None:
    app = create_app()
    transport = MockSourcesTransport("http://mock.test", inner=httpx.ASGITransport(app=app))
    async with httpx.AsyncClient(transport=transport) as client:
        envelope = find_envelope("api.crossref.org", "GET", "nature12373")
        response = await client.get(envelope["request"]["url"], params={"mailto": CONTACT_EMAIL})
        assert response.status_code == 200
        assert response.text == envelope["response"]["body"]
        # An unknown request is a 404 from the mock, not a network error.
        missing = await client.get(
            "https://api.semanticscholar.org/graph/v1/paper/DOI:10.9999/x?fields=title"
        )
        assert missing.status_code == 404


def test_create_http_client_installs_mock_transport_only_when_configured() -> None:
    mocked = create_http_client(Settings(env="test", http_mock_url="http://localhost:8099"))
    assert isinstance(mocked._transport, MockSourcesTransport)
    plain = create_http_client(Settings(env="test"))
    assert not isinstance(plain._transport, MockSourcesTransport)


# --- acceptance: every source client through the running service -----------------

Call = Callable[[SimpleNamespace], Awaitable[Any]]

CASES: list[tuple[str, Call]] = [
    ("arxiv.get_paper(attention)", lambda c: c.arxiv.get_paper(ATTENTION)),
    ("arxiv.get_paper(thermometry)", lambda c: c.arxiv.get_paper(THERMOMETRY)),
    ("arxiv.get_papers(batch)", lambda c: c.arxiv.get_papers([ATTENTION])),
    ("s2.get_paper(arxiv)", lambda c: c.s2.get_paper(ATTENTION)),
    ("s2.get_paper(doi)", lambda c: c.s2.get_paper(NATURE12373)),
    ("s2.get_paper(paywalled)", lambda c: c.s2.get_paper(PAYWALLED)),
    ("s2.get_papers(batch post)", lambda c: c.s2.get_papers([NATURE12373, ATTENTION])),
    ("s2.get_references(attention)", lambda c: c.s2.get_references(ATTENTION)),
    ("s2.get_references(bert, 40+)", lambda c: c.s2.get_references(BERT)),
    ("crossref.get_paper(doi)", lambda c: c.crossref.get_paper(NATURE12373)),
    ("crossref.get_paper(paywalled)", lambda c: c.crossref.get_paper(PAYWALLED)),
    ("crossref.get_references(doi)", lambda c: c.crossref.get_references(NATURE12373)),
    ("biorxiv.get_paper(doi)", lambda c: c.biorxiv.get_paper(BIORXIV)),
    ("pubmed.get_paper(pmid)", lambda c: c.pubmed.get_paper(PMID)),
    ("pubmed.get_paper(pmcid)", lambda c: c.pubmed.get_paper(PMCID)),
    ("pubmed.get_references(pmid)", lambda c: c.pubmed.get_references(PMID)),
    ("pubmed.pmc_oa_pdf", lambda c: c.pubmed.pmc_oa_pdf("PMC7102627")),
    ("unpaywall.get_paper(oa)", lambda c: c.unpaywall.get_paper(NATURE12373)),
    ("unpaywall.get_paper(paywalled)", lambda c: c.unpaywall.get_paper(PAYWALLED)),
]


@pytest.mark.parametrize("name,call", CASES, ids=[name for name, _ in CASES])
async def test_source_client_via_mock_service_matches_fixture_result(name: str, call: Call) -> None:
    # Expected: the same call against the recorded respx fixtures, as in the clients' unit tests.
    harness = Harness()
    with mocked_sources():
        expected = await call(make_clients(harness))
    await harness.aclose()

    # Actual: the same call through a live mock-sources server via PAPERZ_HTTP_MOCK_URL wiring.
    async with mock_server() as mock_url:
        harness = Harness()
        harness.http = create_http_client(Settings(env="test", http_mock_url=mock_url))
        actual = await call(make_clients(harness))
        await harness.aclose()

    assert actual == expected


async def test_pdf_download_and_404_through_mock_service() -> None:
    async with mock_server() as mock_url:
        client = create_http_client(Settings(env="test", http_mock_url=mock_url))
        try:
            pdf = await client.get("https://arxiv.org/pdf/1706.03762")
            assert pdf.status_code == 200
            assert pdf.headers["content-type"] == "application/pdf"
            assert pdf.content.startswith(b"%PDF-") and len(pdf.content) > 10 * 1024
            other = await client.get("https://arxiv.org/pdf/1304.1068")
            assert hashlib.sha256(pdf.content).digest() != hashlib.sha256(other.content).digest()
            missing = await client.get(
                "https://api.semanticscholar.org/graph/v1/paper/DOI:10.9999/missing?fields=title"
            )
            assert missing.status_code == 404
        finally:
            await client.aclose()


async def test_slow_mode_over_real_server() -> None:
    async with mock_server(delay_ms=120) as mock_url:
        client = create_http_client(Settings(env="test", http_mock_url=mock_url))
        try:
            started = time.monotonic()
            response = await client.get("https://arxiv.org/pdf/1706.03762")
            assert response.status_code == 200
            assert time.monotonic() - started >= 0.12
        finally:
            await client.aclose()
