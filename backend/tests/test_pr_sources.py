"""Tests for the S2 title-search endpoint client method
(:meth:`paperz.sources.semantic_scholar.SemanticScholarClient.search_match`,
``GET /graph/v1/paper/search/match``) and the mock-sources synthetic answer for it. respx only —
no live network.
"""

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import ExternalIds, Identifier, IdKind, SourceUnavailable
from paperz.devtools.mock_sources import synthetic_s2_search_match
from paperz.sources.crossref import CrossrefClient
from paperz.sources.semantic_scholar import BASE_URL as S2_BASE
from paperz.sources.semantic_scholar import PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

COLA_TITLE = "Corpus of linguistic acceptability"
COLA_S2_ID = "c01a" * 10  # a 40-hex S2 paper id


def s2_match_key(title: str) -> Any:
    url = f"{S2_BASE}/paper/search/match?" + urlencode({"query": title, "fields": PAPER_FIELDS})
    return key_for("GET", url)


def cola_paper_body() -> dict[str, Any]:
    return {
        "paperId": COLA_S2_ID,
        "title": "Corpus of Linguistic Acceptability",
        "authors": [{"name": "Alex Warstadt", "authorId": "12345"}],
        "year": 2018,
        "venue": "arXiv preprint arXiv:1805.12471",
        "abstract": "We introduce the Corpus of Linguistic Acceptability.",
        "externalIds": {"DOI": "10.48550/arxiv.1805.12471", "ArXiv": "1805.12471"},
        "url": f"https://www.semanticscholar.org/paper/{COLA_S2_ID}",
        "publicationDate": "2018-05-30",
        "referenceCount": 42,
        "openAccessPdf": {"url": "https://arxiv.org/pdf/1805.12471", "status": "GREEN"},
    }


def make_clients(h: Harness, *, cache: bool = True) -> tuple[SemanticScholarClient, CrossrefClient]:
    kwargs: dict[str, Any] = {"cache": h.cache} if cache else {}
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), **kwargs)
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    return s2, crossref


async def test_search_match_returns_the_best_match_paper() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    extra = {s2_match_key(COLA_TITLE): httpx.Response(200, json=cola_paper_body())}
    with mocked_sources([SourceName.S2], extra=extra):
        paper = await s2.search_match(COLA_TITLE)
    assert paper is not None
    assert paper.source == SourceName.S2
    assert paper.ids.s2_id == COLA_S2_ID
    assert paper.ids.doi == "10.48550/arxiv.1805.12471"
    assert paper.ids.arxiv_id == "1805.12471"
    assert paper.title == "Corpus of Linguistic Acceptability"
    assert paper.year == 2018
    assert paper.authors and paper.authors[0].name == "Alex Warstadt"
    await h.aclose()


async def test_search_match_404_is_no_match() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    with mocked_sources([SourceName.S2]):  # unknown request -> 404
        assert await s2.search_match("A paper S2 does not know") is None
    await h.aclose()


async def test_search_match_empty_query_does_not_call() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2], inspect=inspect):
        assert await s2.search_match("   ") is None
    assert requests == []
    await h.aclose()


async def test_search_match_caches_response_and_stores_paper_under_its_ids() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    extra = {s2_match_key(COLA_TITLE): httpx.Response(200, json=cola_paper_body())}
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2], extra=extra, inspect=inspect):
        first = await s2.search_match(COLA_TITLE)
        second = await s2.search_match(COLA_TITLE)
    assert first is not None and second is not None
    # The second call was served from the response cache: exactly one HTTP request.
    assert len(requests) == 1
    # ... and the found paper is in the per-identifier cache under its own ids, so a later
    # get_paper by DOI/S2 id needs no HTTP either.
    with mocked_sources([SourceName.S2], inspect=inspect):
        by_doi = await s2.get_paper(Identifier(kind=IdKind.DOI, value="10.48550/arxiv.1805.12471"))
    assert by_doi is not None and by_doi.ids.s2_id == COLA_S2_ID
    assert len(requests) == 1  # no new HTTP request
    cached = await s2.cached_paper(ExternalIds(s2_id=COLA_S2_ID))
    assert cached is not None and cached.title == "Corpus of Linguistic Acceptability"
    await h.aclose()


async def test_search_match_open_breaker_raises_source_unavailable() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    await h.breaker.trip(SourceName.S2, h.clock() + timedelta(minutes=10))
    with mocked_sources([SourceName.S2]):
        try:
            await s2.search_match(COLA_TITLE)
            raise AssertionError("expected SourceUnavailable")
        except SourceUnavailable:
            pass
    await h.aclose()


async def test_search_match_permanent_error_raises_source_error() -> None:
    from paperz.contracts.sources import SourceError

    h = Harness()
    s2, _ = make_clients(h)
    extra = {s2_match_key(COLA_TITLE): httpx.Response(400, json={"error": "bad query"})}
    with mocked_sources([SourceName.S2], extra=extra):
        try:
            await s2.search_match(COLA_TITLE)
            raise AssertionError("expected SourceError")
        except SourceError as exc:
            assert "400" in str(exc)
    await h.aclose()


def test_mock_synthetic_search_match_is_deterministic_and_titled_by_the_query() -> None:
    first = synthetic_s2_search_match("Corpus of linguistic acceptability")
    second = synthetic_s2_search_match("corpus  of linguistic acceptability ")
    assert first["title"] == "Corpus of linguistic acceptability"
    assert first["paperId"] == second["paperId"]  # same canonical query -> same paper
    assert first["externalIds"]["DOI"]
    assert first["year"] and first["authors"]


async def test_search_match_non_json_body_raises_source_error() -> None:
    from paperz.contracts.sources import SourceError

    h = Harness()
    s2, _ = make_clients(h)
    html = httpx.Response(200, text="<html>landing</html>", headers={"content-type": "text/html"})
    with mocked_sources([SourceName.S2], extra={s2_match_key(COLA_TITLE): html}):
        try:
            await s2.search_match(COLA_TITLE)
            raise AssertionError("expected SourceError")
        except SourceError as exc:
            assert "invalid JSON" in str(exc)
    await h.aclose()


async def test_crossref_search_bibliographic_non_json_body_raises_source_error() -> None:
    from paperz.contracts.sources import SourceError
    from paperz.sources.crossref import BASE_URL as CROSSREF_BASE

    h = Harness()
    _, crossref = make_clients(h)
    url = f"{CROSSREF_BASE}/works?query.bibliographic=x&rows=5"
    html = httpx.Response(200, text="<html>landing</html>", headers={"content-type": "text/html"})
    with mocked_sources([], extra={key_for("GET", url): html}):
        try:
            await crossref.search_bibliographic("x")
            raise AssertionError("expected SourceError")
        except SourceError as exc:
            assert "invalid JSON" in str(exc)
    await h.aclose()


async def test_mock_crossref_title_search_answers_no_match() -> None:
    from paperz.devtools.mock_sources import create_app
    from tests.test_mock_sources import asgi_client

    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get("/_/api.crossref.org/works?query.bibliographic=anything&rows=5")
    assert response.status_code == 200
    assert response.json()["message"]["items"] == []


async def test_search_match_unwraps_the_documented_data_envelope() -> None:
    # Shape of a real S2 response (observed live): the best match wrapped in {"data": [...]}.
    h = Harness()
    s2, _ = make_clients(h)
    body = {"data": [{**cola_paper_body(), "matchScore": 115.8}]}
    extra = {s2_match_key(COLA_TITLE): httpx.Response(200, json=body)}
    with mocked_sources([SourceName.S2], extra=extra):
        paper = await s2.search_match(COLA_TITLE)
    assert paper is not None
    assert paper.title == "Corpus of Linguistic Acceptability"
    assert paper.year == 2018
    await h.aclose()


async def test_search_match_empty_data_envelope_is_no_match() -> None:
    h = Harness()
    s2, _ = make_clients(h)
    extra = {s2_match_key(COLA_TITLE): httpx.Response(200, json={"data": []})}
    with mocked_sources([SourceName.S2], extra=extra):
        assert await s2.search_match(COLA_TITLE) is None
    await h.aclose()


async def test_mock_s2_search_match_uses_the_data_envelope() -> None:
    from urllib.parse import quote

    from paperz.devtools.mock_sources import create_app
    from tests.test_mock_sources import asgi_client

    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get(
            "/_/api.semanticscholar.org/graph/v1/paper/search/match?query="
            + quote("Corpus of linguistic acceptability")
        )
    assert response.status_code == 200
    body = response.json()
    assert body["data"][0]["title"] == "Corpus of linguistic acceptability"
