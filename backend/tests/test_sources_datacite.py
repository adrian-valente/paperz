"""DataCite client tests against the hand-written synthetic fixtures (tests/fixtures/datacite).

DataCite metadata is CC0, but no live response is recorded: the envelopes are invented.
"""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.sources.datacite import BASE_URL, DataCiteClient
from tests.fixture_support import Harness, key_for, mocked_sources

ALPHAXIV = Identifier(kind=IdKind.DOI, value="10.83249/5c31-7598")
MINIMAL = Identifier(kind=IdKind.DOI, value="10.9999/pz-dc-minimal")
MISSING = Identifier(kind=IdKind.DOI, value="10.9999/missing")


async def test_get_paper_maps_the_full_record() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    with mocked_sources([SourceName.DATACITE]):
        paper = await datacite.get_paper(ALPHAXIV)
    assert paper is not None
    assert paper.source == SourceName.DATACITE
    assert paper.ids.doi == "10.83249/5c31-7598"
    # The first title without a titleType wins.
    assert paper.title == "A Study of Synthetic Reasoning in Large Models"
    # givenName + familyName preferred, else name; an organizational creator stays as written.
    assert [a.name for a in paper.authors] == [
        "Ada Venn",
        "Grace Hopper",
        "Example Research Consortium",
    ]
    assert paper.year == 2026
    assert paper.publication_date is not None and paper.publication_date.isoformat() == "2026-11-03"
    assert paper.venue == "Transactions on Synthetic Intelligence"
    assert paper.abstract is not None and paper.abstract.startswith("We study synthetic reasoning")
    assert paper.landing_url == "https://www.alphaxiv.example.org/abs/2611.mistral-large-4"
    # Only relatedIdentifiers with relationType References AND a DOI become references.
    assert paper.references is not None
    assert [ref.ids.doi for ref in paper.references] == ["10.83249/aaa-111", "10.83249/bbb-222"]
    await h.aclose()


async def test_get_paper_maps_the_minimal_record() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    with mocked_sources([SourceName.DATACITE]):
        paper = await datacite.get_paper(MINIMAL)
    assert paper is not None
    # A titleType-bearing title is skipped even when it comes first.
    assert paper.title == "The Real Minimal Title"
    assert [a.name for a in paper.authors] == ["Alan Turing"]
    assert paper.year == 2024
    # No Issued date: the Available one is used; a bare year parses to January 1st.
    assert paper.publication_date is not None and paper.publication_date.isoformat() == "2024-01-01"
    # No container: the publisher object's name is the venue.
    assert paper.venue == "Mock Synthetic Publisher"
    assert paper.abstract is None
    assert paper.references == []
    await h.aclose()


async def test_get_references_returns_the_doi_references() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    with mocked_sources([SourceName.DATACITE]):
        refs = await datacite.get_references(ALPHAXIV)
        paper = await datacite.get_paper(ALPHAXIV)
    assert refs is not None and [ref.ids.doi for ref in refs] == [
        "10.83249/aaa-111",
        "10.83249/bbb-222",
    ]
    assert paper is not None and refs == paper.references
    await h.aclose()


async def test_not_found_returns_none() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    with mocked_sources([SourceName.DATACITE]):
        assert await datacite.get_paper(MISSING) is None
        assert await datacite.get_references(MISSING) is None
    await h.aclose()


async def test_only_doi_is_supported() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    assert datacite.supports(ALPHAXIV)
    assert not datacite.supports(Identifier(kind=IdKind.ARXIV, value="1706.03762"))
    with pytest.raises(SourceError, match="unsupported identifier"):
        await datacite.get_paper(Identifier(kind=IdKind.ARXIV, value="1706.03762"))
    await h.aclose()


async def test_http_error_raises_source_error() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    url = f"{BASE_URL}/dois/10.83249%2Fboom"
    with (
        mocked_sources([], extra={key_for("GET", url): httpx.Response(500, json={"errors": []})}),
        pytest.raises(SourceError, match="HTTP 500"),
    ):
        await datacite.get_paper(Identifier(kind=IdKind.DOI, value="10.83249/boom"))
    await h.aclose()


async def test_malformed_body_raises_source_error() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    url = f"{BASE_URL}/dois/10.83249%2Fmalformed"
    with (
        mocked_sources([], extra={key_for("GET", url): httpx.Response(200, content=b"not json")}),
        pytest.raises(SourceError, match="invalid JSON"),
    ):
        await datacite.get_paper(Identifier(kind=IdKind.DOI, value="10.83249/malformed"))
    await h.aclose()


async def test_request_goes_to_dois_with_the_encoded_doi() -> None:
    h = Harness()
    datacite = DataCiteClient(h.source_http(SourceName.DATACITE))
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.DATACITE], inspect=seen.append):
        await datacite.get_paper(ALPHAXIV)
    assert seen and str(seen[0].url) == f"{BASE_URL}/dois/10.83249%2F5c31-7598"
    await h.aclose()
