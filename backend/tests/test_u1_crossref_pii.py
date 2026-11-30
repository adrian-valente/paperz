"""U1: ``CrossrefClient.lookup_by_alternative_id`` — ``GET /works?filter=alternative-id:<id>``.

The lookup that resolves Elsevier PII URLs without fetching the publisher page (U1):
``paperz.pipeline.resolve_url`` sends the normalized PII and accepts only an unambiguous
single DOI-bearing answer. These tests pin the request shape (filter, rows, polite mailto) and
the response parsing through the shared HTTP layer; all HTTP is mocked with respx.
"""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import SourceError
from paperz.sources.crossref import BASE_URL as CROSSREF_BASE
from paperz.sources.crossref import CrossrefClient
from tests.fixture_support import Harness, key_for, mocked_sources

WORKS = f"{CROSSREF_BASE}/works"
PII = "S0959438817300429"
PII_URL = f"{WORKS}?filter=alternative-id:{PII}&rows=2"


def _pii_body() -> dict[str, object]:
    return {
        "status": "ok",
        "message": {
            "total-results": 2,
            "items": [
                {
                    "DOI": "10.1016/J.CONB.2017.06.003",  # lowercased on mapping
                    "title": ["A concrete title"],
                    "author": [{"given": "Ann", "family": "Author"}],
                    "issued": {"date-parts": [[2017, 6, 1]]},
                    "container-title": ["Current Opinion in Neurobiology"],
                    "alternative-id": [PII],
                    "resource": {
                        "primary": {
                            "URL": "https://www.sciencedirect.com/science/article/pii/S0959438817300429"
                        }
                    },
                    "URL": "https://doi.org/10.1016/j.conb.2017.06.003",
                },
                "not-a-dict",  # skipped
                {"title": ["A work without a DOI"]},  # kept: the caller applies the rule
            ],
        },
    }


async def test_lookup_by_alternative_id_sends_filter_rows_and_mailto() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF), contact_email="dev@example.com")
    seen: list[httpx.Request] = []
    extra = {key_for("GET", PII_URL): httpx.Response(200, json=_pii_body())}
    with mocked_sources([], inspect=seen.append, extra=extra):
        hits = await crossref.lookup_by_alternative_id(PII, rows=2)
    assert [p.ids.doi for p in hits] == ["10.1016/j.conb.2017.06.003", None]
    first = hits[0]
    assert first.title == "A concrete title"
    assert first.year == 2017 and first.venue == "Current Opinion in Neurobiology"
    assert first.authors and first.authors[0].name == "Ann Author"
    # the publisher landing URL wins over the doi.org URL (host-consistency bonus source)
    assert (
        first.landing_url == "https://www.sciencedirect.com/science/article/pii/S0959438817300429"
    )
    assert hits[1].landing_url is None
    assert seen and seen[0].url.params["filter"] == f"alternative-id:{PII}"
    assert seen[0].url.params["rows"] == "2"
    assert seen[0].url.params["mailto"] == "dev@example.com"  # polite pool
    await h.aclose()


async def test_lookup_by_alternative_id_default_rows_is_two() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    url = f"{WORKS}?filter=alternative-id:{PII}&rows=2"
    seen: list[httpx.Request] = []
    with mocked_sources(
        [], inspect=seen.append, extra={key_for("GET", url): httpx.Response(200, json=_pii_body())}
    ):
        await crossref.lookup_by_alternative_id(PII)
    assert seen and seen[0].url.params["rows"] == "2"
    await h.aclose()


async def test_lookup_by_alternative_id_404_returns_empty() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    with mocked_sources([], extra={key_for("GET", PII_URL): httpx.Response(404, json={})}):
        assert await crossref.lookup_by_alternative_id(PII, rows=2) == []
    await h.aclose()


async def test_lookup_by_alternative_id_other_4xx_is_an_error() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    extra = {key_for("GET", PII_URL): httpx.Response(400, json={"error": "bad"})}
    with (
        mocked_sources([], extra=extra),
        pytest.raises(SourceError, match="HTTP 400"),
    ):
        await crossref.lookup_by_alternative_id(PII, rows=2)
    await h.aclose()


async def test_lookup_by_alternative_id_malformed_response_is_an_error() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    body = {"status": "ok", "message": {"items": "not-a-list"}}
    with (
        mocked_sources([], extra={key_for("GET", PII_URL): httpx.Response(200, json=body)}),
        pytest.raises(SourceError, match="malformed response"),
    ):
        await crossref.lookup_by_alternative_id(PII, rows=2)
    await h.aclose()
