"""Unpaywall client tests against fixtures recorded live (tests/fixtures/unpaywall).

Re-record with ``PAPERZ_CONTACT_EMAIL=... python -m paperz.devtools.record_fixtures --only
unpaywall``; the email is scrubbed from the recorded URLs.
"""

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.core.http import cache_key
from paperz.sources.unpaywall import UnpaywallClient
from tests.fixture_support import Harness, key_for, mocked_sources

OA_DOI = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
CLOSED_DOI = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")
V2 = "https://api.unpaywall.org/v2"


async def test_get_paper_oa_best_location_first() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    with mocked_sources([SourceName.UNPAYWALL]):
        paper = await unpaywall.get_paper(OA_DOI)
    assert paper is not None
    assert paper.source == SourceName.UNPAYWALL
    assert paper.ids.doi == "10.1038/nature12373"
    assert paper.title == "Nanometre-scale thermometry in a living cell"
    assert paper.venue == "Nature"
    assert paper.year == 2013
    assert paper.publication_date is not None and str(paper.publication_date) == "2013-07-31"
    assert paper.authors[0].name == "G. Kucsko"
    assert paper.landing_url == "https://doi.org/10.1038/nature12373"
    urls = [c.url for c in paper.pdf_candidates]
    # best_oa_location first (PMC only offers a landing page: url_for_pdf is null, so the client
    # falls back to `url` and T5's download validation decides), then the remaining
    # oa_locations, deduplicated by url.
    assert urls == [
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC4221854/",
        "https://arxiv.org/pdf/1304.1068",
    ]
    assert all(c.source == SourceName.UNPAYWALL for c in paper.pdf_candidates)
    assert paper.pdf_candidates[0].is_published_version is False  # acceptedVersion
    assert paper.pdf_candidates[1].is_published_version is False  # submittedVersion (arXiv)
    assert paper.references is None
    await h.aclose()


async def test_paywalled_doi_has_no_candidates() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    with mocked_sources([SourceName.UNPAYWALL]):
        paper = await unpaywall.get_paper(CLOSED_DOI)
    assert paper is not None
    assert paper.ids.doi == "10.1038/nature09634"
    assert paper.pdf_candidates == []
    await h.aclose()


async def test_email_is_required_and_sent_as_param() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.UNPAYWALL], inspect=seen.append):
        await unpaywall.get_paper(OA_DOI)
    assert seen and all(r.url.params.get("email") == "team@example.org" for r in seen)
    # ... but scrubbed from cache keys
    assert all("team@example.org" not in cache_key("GET", str(r.url), None) for r in seen)
    await h.aclose()


async def test_no_email_refuses_to_call() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email=None)
    seen: list[httpx.Request] = []
    with (
        mocked_sources([SourceName.UNPAYWALL], inspect=seen.append),
        pytest.raises(SourceError, match="PAPERZ_CONTACT_EMAIL"),
    ):
        await unpaywall.get_paper(OA_DOI)
    assert seen == []  # no request left the process
    await h.aclose()


async def test_different_emails_share_one_cache_entry() -> None:
    h = Harness()
    a = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="a@example.org")
    b = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="b@example.org")
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.UNPAYWALL], inspect=seen.append):
        first = await a.get_paper(OA_DOI)
        second = await b.get_paper(OA_DOI)  # same cache key despite the different email
    assert first == second
    assert len(seen) == 1
    await h.aclose()


async def test_not_found_returns_none() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    url = f"{V2}/10.9999/missing?email=team@example.org"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(404, json={})}):
        assert (
            await unpaywall.get_paper(Identifier(kind=IdKind.DOI, value="10.9999/missing")) is None
        )
    await h.aclose()


async def test_authors_in_given_family_format() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    url = f"{V2}/10.1234/old-format?email=team@example.org"
    body = {
        "doi": "10.1234/old-format",
        "title": "Old author format",
        "z_authors": [{"given": "Ada", "family": "Lovelace"}, {"family": "Babbage"}],
        "oa_locations": [],
    }
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, json=body)}):
        paper = await unpaywall.get_paper(Identifier(kind=IdKind.DOI, value="10.1234/old-format"))
    assert paper is not None
    assert [a.name for a in paper.authors] == ["Ada Lovelace", "Babbage"]
    await h.aclose()


async def test_only_doi_supported() -> None:
    h = Harness()
    unpaywall = UnpaywallClient(h.source_http(SourceName.UNPAYWALL), email="team@example.org")
    assert unpaywall.supports(OA_DOI)
    assert not unpaywall.supports(Identifier(kind=IdKind.ARXIV, value="1706.03762"))
    await h.aclose()
