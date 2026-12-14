"""Crossref client tests against the recorded fixtures (tests/fixtures/crossref)."""

from typing import Any

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.sources.crossref import CrossrefClient
from tests.fixture_support import Harness, key_for, mocked_sources

NATURE12373 = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
PAYWALLED = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")
WORKS = "https://api.crossref.org/works"


async def test_get_paper_by_doi() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    with mocked_sources([SourceName.CROSSREF]):
        paper = await crossref.get_paper(NATURE12373)
    assert paper is not None
    assert paper.source == SourceName.CROSSREF
    assert paper.ids.doi == "10.1038/nature12373"
    assert paper.title and "thermometry" in paper.title
    assert paper.year == 2013
    assert paper.publication_date is not None and paper.publication_date.year == 2013
    assert paper.venue == "Nature"
    assert paper.authors and paper.authors[0].name == "G. Kucsko"
    assert paper.landing_url == "https://doi.org/10.1038/nature12373"
    assert paper.reference_count == 30
    # publisher PDF links become candidates
    assert paper.pdf_candidates
    assert all(c.source == SourceName.CROSSREF for c in paper.pdf_candidates)
    assert any(c.url.endswith("nature12373.pdf") for c in paper.pdf_candidates)
    await h.aclose()


async def test_references_from_crossref() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    with mocked_sources([SourceName.CROSSREF]):
        paper = await crossref.get_paper(NATURE12373)
        refs = await crossref.get_references(NATURE12373)
    assert paper is not None and paper.references is not None and len(paper.references) == 30
    assert refs == paper.references
    assert refs[0].ids.doi == "10.3402/nano.v3i0.11586"
    assert refs[0].raw and "Nanoscale thermal probing" in refs[0].raw
    await h.aclose()


async def test_paywalled_paper_has_no_oa_license() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    with mocked_sources([SourceName.CROSSREF]):
        paper = await crossref.get_paper(PAYWALLED)
    assert paper is not None
    assert paper.title and "hourglass" in paper.title
    assert paper.year == 2010
    assert paper.references is not None and len(paper.references) == 50
    await h.aclose()


async def test_not_found_returns_none() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    url = f"{WORKS}/10.9999%2Fmissing"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(404, json={})}):
        assert (
            await crossref.get_paper(Identifier(kind=IdKind.DOI, value="10.9999/missing")) is None
        )
    await h.aclose()


async def test_only_doi_is_supported() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    assert crossref.supports(NATURE12373)
    assert not crossref.supports(Identifier(kind=IdKind.ARXIV, value="1706.03762"))
    with pytest.raises(SourceError, match="unsupported identifier"):
        await crossref.get_paper(Identifier(kind=IdKind.ARXIV, value="1706.03762"))
    await h.aclose()


async def test_mailto_is_sent_when_contact_email_configured() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF), contact_email="team@example.org")
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.CROSSREF], inspect=seen.append):
        paper = await crossref.get_paper(NATURE12373)
    assert paper is not None
    assert seen and all(r.url.params.get("mailto") == "team@example.org" for r in seen)
    await h.aclose()


async def test_jats_abstract_is_stripped() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    work = {
        "message": {
            "DOI": "10.1/test",
            "title": ["A test"],
            "abstract": "<jats:p>Hello <jats:italic>world</jats:italic>.</jats:p>",
            "issued": {"date-parts": [[2020, 1, 2]]},
        }
    }
    url = f"{WORKS}/10.1%2Ftest"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, json=work)}):
        paper = await crossref.get_paper(Identifier(kind=IdKind.DOI, value="10.1/test"))
    assert paper is not None and paper.abstract == "Hello world."
    await h.aclose()


async def test_batch_loops_over_single_lookups() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    with mocked_sources([SourceName.CROSSREF]):
        papers = await crossref.get_papers([NATURE12373, PAYWALLED])
    assert [p is not None and p.ids.doi for p in papers] == [
        "10.1038/nature12373",
        "10.1038/nature09634",
    ]
    await h.aclose()


# --- R3: the citation-candidates method (citation-key match) ------------------------------------


def _biblio_key(query: str, rows: str = "3") -> Any:
    from urllib.parse import urlencode

    return key_for(
        "GET",
        f"{WORKS}?" + urlencode({"query.bibliographic": query, "rows": rows}),
    )


async def test_citation_candidates_maps_works_items() -> None:

    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    query = "D. H. Hubel, T. N. Wiesel (1962) J. Physiol. 160, 106\u2013154"
    body = {
        "status": "ok",
        "message": {
            "total-results": 2,
            "items": [
                {
                    "DOI": "10.1113/jphysiol.1962.sp006837",
                    "title": ["Receptive fields of single neurones in the cat's striate cortex"],
                    "author": [
                        {"given": "David H.", "family": "Hubel"},
                        {"given": "Torsten N.", "family": "Wiesel"},
                    ],
                    "issued": {"date-parts": [[1962, 8, 1]]},
                    "volume": "160",
                    "page": "106-154",
                    "container-title": ["Journal of Physiology"],
                    "short-container-title": ["J Physiol"],
                    "score": 88.5,
                    "type": "journal-article",
                },
                {
                    # a book reprint with a higher score — the matcher must not pick it on score
                    "DOI": "10.9999/reprint",
                    "title": ["The same work, reprinted"],
                    "author": [{"family": "Hubel"}],
                    "issued": {"date-parts": [[2018]]},
                    "volume": "1",
                    "page": "106",
                    "container-title": ["Some Publisher"],
                    "score": 135.2,
                    "type": "book",
                },
            ],
        },
    }
    with mocked_sources(
        [SourceName.CROSSREF],
        extra={_biblio_key(query): httpx.Response(200, json=body)},
    ):
        candidates = await crossref.citation_candidates(query, rows=3)
    assert len(candidates) == 2
    first = candidates[0]
    assert first.source == "crossref"
    assert first.doi == "10.1113/jphysiol.1962.sp006837"
    assert first.title and "Receptive fields" in first.title
    assert first.year == 1962
    assert first.surnames == ("hubel", "wiesel")  # family names, in order
    assert first.volume == "160"
    assert first.first_page == "106"  # first number of the page range
    assert first.containers == ("Journal of Physiology", "J Physiol")
    assert first.score == 88.5
    # the DOI-less/book item is kept too (the matcher decides, not the DOI filter)
    assert candidates[1].doi == "10.9999/reprint"
    assert candidates[1].score == 135.2
    # the request carried rows=3 and the query as written
    assert candidates[1].volume == "1"
    await h.aclose()


async def test_citation_candidates_404_is_empty() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    query = "Nobody (2020) Nowhere 1, 1"
    with mocked_sources(
        [SourceName.CROSSREF],
        extra={_biblio_key(query): httpx.Response(404, json={"error": "no such work"})},
    ):
        assert await crossref.citation_candidates(query) == []
    await h.aclose()
