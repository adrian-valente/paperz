"""bioRxiv/medRxiv client tests against the recorded fixture (tests/fixtures/biorxiv)."""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.sources.biorxiv import BiorxivClient
from tests.fixture_support import Harness, key_for, mocked_sources

PREPRINT = Identifier(kind=IdKind.DOI, value="10.1101/2020.04.28.066217")
BIORXIV_DETAILS = "https://api.biorxiv.org/details"

MEDRXIV_BODY = {
    "collection": [
        {
            "doi": "10.1101/2021.01.01.000001",
            "version": "3",
            "date": "2021-01-05",
            "title": "A medRxiv preprint",
            "authors": "Doe, J.; Roe, R.",
            "abstract": "Abstract text.",
            "published": "NA",
        }
    ]
}


async def test_get_paper_preprint_later_published() -> None:
    h = Harness()
    biorxiv = BiorxivClient(h.source_http(SourceName.BIORXIV))
    with mocked_sources([SourceName.BIORXIV]):
        paper = await biorxiv.get_paper(PREPRINT)
    assert paper is not None
    assert paper.source == SourceName.BIORXIV
    assert paper.ids.doi == "10.1101/2020.04.28.066217"
    assert paper.title == "Notch and TLR signaling coordinate monocyte cell fate and inflammation"
    assert paper.year == 2020
    assert paper.publication_date is not None and str(paper.publication_date) == "2020-05-01"
    assert paper.authors[0].name == "J. Gamrekelashvili"
    assert paper.abstract and "Ly6Chi" in paper.abstract
    assert paper.landing_url == "https://www.biorxiv.org/content/10.1101/2020.04.28.066217v1"
    assert paper.pdf_candidates == [paper.pdf_candidates[0]] and paper.pdf_candidates[0].url == (
        "https://www.biorxiv.org/content/10.1101/2020.04.28.066217v1.pdf"
    )
    assert paper.pdf_candidates[0].is_published_version is False
    assert paper.references is None
    await h.aclose()


async def test_supports_only_biorxiv_dois() -> None:
    h = Harness()
    biorxiv = BiorxivClient(h.source_http(SourceName.BIORXIV))
    assert biorxiv.supports(PREPRINT)
    assert not biorxiv.supports(Identifier(kind=IdKind.DOI, value="10.1038/nature12373"))
    with pytest.raises(SourceError, match="unsupported identifier"):
        await biorxiv.get_paper(Identifier(kind=IdKind.DOI, value="10.1038/nature12373"))
    await h.aclose()


async def test_medrxiv_fallback() -> None:
    h = Harness()
    biorxiv = BiorxivClient(h.source_http(SourceName.BIORXIV))
    biorxiv_url = f"{BIORXIV_DETAILS}/biorxiv/10.1101/2021.01.01.000001"
    medrxiv_url = f"{BIORXIV_DETAILS}/medrxiv/10.1101/2021.01.01.000001"
    extra = {
        key_for("GET", biorxiv_url): httpx.Response(404, json={}),
        key_for("GET", medrxiv_url): httpx.Response(200, json=MEDRXIV_BODY),
    }
    with mocked_sources([], extra=extra):
        paper = await biorxiv.get_paper(
            Identifier(kind=IdKind.DOI, value="10.1101/2021.01.01.000001")
        )
    assert paper is not None
    assert paper.landing_url == "https://www.medrxiv.org/content/10.1101/2021.01.01.000001v3"
    assert paper.authors[0].name == "J. Doe"
    await h.aclose()


async def test_not_found_on_either_server_returns_none() -> None:
    h = Harness()
    biorxiv = BiorxivClient(h.source_http(SourceName.BIORXIV))
    doi = "10.1101/9999.99.999999"
    extra = {
        key_for("GET", f"{BIORXIV_DETAILS}/biorxiv/{doi}"): httpx.Response(404, json={}),
        key_for("GET", f"{BIORXIV_DETAILS}/medrxiv/{doi}"): httpx.Response(404, json={}),
    }
    with mocked_sources([], extra=extra):
        assert await biorxiv.get_paper(Identifier(kind=IdKind.DOI, value=doi)) is None
    await h.aclose()
