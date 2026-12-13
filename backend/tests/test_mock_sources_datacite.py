"""Tests for the mock-sources service's DataCite routes (synthetic mode): a deterministic
synthetic record for the :data:`SYNTHETIC_DATACITE_DOI_PREFIX` DOIs and a 404 for every other
DOI, so the E2E stack never calls the real DataCite."""

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind
from paperz.core.http import SourceHttpClient, create_http_client
from paperz.core.ratelimit import CACHE_TTL_S, RATE_LIMITS
from paperz.core.settings import Settings
from paperz.devtools.mock_sources import (
    DATACITE_HOST,
    SYNTHETIC_DATACITE_DOI_PREFIX,
    create_app,
)
from paperz.sources.datacite import DataCiteClient
from tests.fixture_support import Harness
from tests.test_mock_sources import asgi_client, mock_server

DC_DOI = SYNTHETIC_DATACITE_DOI_PREFIX + "e2e-000001"
OTHER_DOI = "10.9999/pz-not-datacite-1"


async def test_synthetic_datacite_record_for_the_prefix_dois() -> None:
    async with asgi_client(create_app(synthetic=True)) as client:
        response = await client.get(f"/_/{DATACITE_HOST}/dois/{DC_DOI.replace('/', '%2F')}")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["type"] == "dois"
    attributes = data["attributes"]
    assert attributes["doi"] == DC_DOI
    assert attributes["titles"] and attributes["creators"]
    assert any(c.get("nameType") == "Organizational" for c in attributes["creators"])
    assert attributes["descriptions"][0]["descriptionType"] == "Abstract"
    refs = attributes["relatedIdentifiers"]
    assert all(r["relationType"] == "References" for r in refs)
    # Deterministic: the same DOI always yields the same record.
    async with asgi_client(create_app(synthetic=True)) as client:
        again = await client.get(f"/_/{DATACITE_HOST}/dois/{DC_DOI.replace('/', '%2F')}")
    assert again.json() == response.json()


async def test_unknown_datacite_doi_gets_404() -> None:
    async with asgi_client(create_app(synthetic=True)) as client:
        response = await client.get(f"/_/{DATACITE_HOST}/dois/{OTHER_DOI.replace('/', '%2F')}")
    assert response.status_code == 404


async def test_unknown_datacite_doi_404s_without_synthetic_mode_too() -> None:
    async with asgi_client(create_app()) as client:
        response = await client.get(f"/_/{DATACITE_HOST}/dois/{OTHER_DOI.replace('/', '%2F')}")
    assert response.status_code == 404


async def test_datacite_client_reads_the_synthetic_world_through_the_mock_transport() -> None:
    """End to end through ``MockSourcesTransport``: the client's request to api.datacite.org is
    rewritten to the mock service and answered synthetically."""
    h = Harness()
    async with mock_server(synthetic=True) as base:
        settings = Settings(http_mock_url=base)
        async with create_http_client(settings) as http:
            source_http = SourceHttpClient(
                SourceName.DATACITE,
                http,
                cache=h.cache,
                rate_limiter=h.limiter,
                breaker=h.breaker,
                rate=RATE_LIMITS[SourceName.DATACITE],
                cache_ttl_s=CACHE_TTL_S[SourceName.DATACITE],
                clock=h.clock,
                sleep=h.sleep,
                rng=h.rng,
                on_trip=h.on_trip,
            )
            client = DataCiteClient(source_http)
            paper = await client.get_paper(Identifier(kind=IdKind.DOI, value=DC_DOI))
            missing = await client.get_paper(Identifier(kind=IdKind.DOI, value=OTHER_DOI))
    assert paper is not None
    assert paper.source == SourceName.DATACITE
    assert paper.ids.doi == DC_DOI
    assert paper.title is not None
    assert paper.abstract is not None
    assert paper.references is not None and len(paper.references) == 2
    assert missing is None
    await h.aclose()
