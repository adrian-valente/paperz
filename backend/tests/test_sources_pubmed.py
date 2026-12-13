"""PubMed client tests against the recorded fixtures (tests/fixtures/pubmed)."""

from typing import Any

import httpx
import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceError
from paperz.sources.pubmed import EUROPEPMC_BASE_URL, EUTILS_BASE_URL, PubMedClient
from tests.fixture_support import Harness, key_for, mocked_sources

PMID = Identifier(kind=IdKind.PMID, value="32142651")
PMCID = Identifier(kind=IdKind.PMCID, value="PMC7102627")
ESUMMARY = f"{EUTILS_BASE_URL}/esummary.fcgi"
EFETCH = f"{EUTILS_BASE_URL}/efetch.fcgi"
EPMC_SEARCH = f"{EUROPEPMC_BASE_URL}/search"


async def test_get_paper_by_pmid() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    with mocked_sources([SourceName.PUBMED]):
        paper = await pubmed.get_paper(PMID)
    assert paper is not None
    assert paper.source == SourceName.PUBMED
    assert paper.ids.pmid == "32142651"
    assert paper.ids.pmcid == "PMC7102627"
    assert paper.ids.doi == "10.1016/j.cell.2020.02.052"
    assert paper.title and "SARS-CoV-2 Cell Entry" in paper.title
    assert paper.authors[0].name == "Hoffmann M"
    assert paper.year == 2020
    assert paper.venue == "Cell"
    assert paper.landing_url == "https://pubmed.ncbi.nlm.nih.gov/32142651/"
    assert paper.abstract and "SARS-coronavirus 2" in paper.abstract
    assert paper.references is not None and len(paper.references) == 62
    # PMC OA PDF candidate via the Europe PMC lookup
    assert paper.pdf_candidates
    assert paper.pdf_candidates[0].url == "https://europepmc.org/articles/PMC7102627?pdf=render"
    assert paper.pdf_candidates[0].source == SourceName.PUBMED
    await h.aclose()


async def test_get_paper_by_pmcid_delegates_to_pmid() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    with mocked_sources([SourceName.PUBMED]):
        paper = await pubmed.get_paper(PMCID)
    assert paper is not None
    assert paper.ids.pmcid == "PMC7102627"
    assert paper.ids.pmid == "32142651"
    assert paper.title and "SARS-CoV-2 Cell Entry" in paper.title
    assert paper.pdf_candidates and "europepmc.org" in paper.pdf_candidates[0].url
    await h.aclose()


async def test_pmc_oa_pdf_lookup() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    with mocked_sources([SourceName.PUBMED]):
        candidate = await pubmed.pmc_oa_pdf("PMC7102627")
    assert candidate is not None
    assert candidate.url == "https://europepmc.org/articles/PMC7102627?pdf=render"
    assert candidate.source == SourceName.PUBMED
    await h.aclose()


async def test_pmc_oa_pdf_non_oa_returns_none() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    body = {
        "hitCount": 1,
        "resultList": {
            "result": [
                {
                    "pmcid": "PMC1234567",
                    "isOpenAccess": "N",
                    "hasPDF": "N",
                    "fullTextUrlList": {"fullTextUrl": []},
                }
            ]
        },
    }
    url = f"{EPMC_SEARCH}?query=1234567&format=json&resultType=core"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, json=body)}):
        assert await pubmed.pmc_oa_pdf("PMC1234567") is None
    await h.aclose()


async def test_tool_email_and_api_key_are_sent() -> None:
    h = Harness()
    pubmed = PubMedClient(
        h.source_http(SourceName.PUBMED),
        email="team@example.org",
        api_key="ncbi-secret",
    )
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.PUBMED], inspect=seen.append):
        await pubmed.get_paper(PMID)
    eutils = [r for r in seen if "eutils" in r.url.host]
    assert eutils and all(
        r.url.params.get("tool") == "paperz"
        and r.url.params.get("email") == "team@example.org"
        and r.url.params.get("api_key") == "ncbi-secret"
        for r in eutils
    )
    # secrets never reach a cache key
    from paperz.core.http import cache_key

    assert all("ncbi-secret" not in cache_key("GET", str(r.url), None) for r in seen)
    assert all("team@example.org" not in cache_key("GET", str(r.url), None) for r in seen)
    await h.aclose()


async def test_supports_pmid_and_pmcid_only() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    assert pubmed.supports(PMID) and pubmed.supports(PMCID)
    assert not pubmed.supports(Identifier(kind=IdKind.DOI, value="10.1/x"))
    with pytest.raises(SourceError, match="unsupported identifier"):
        await pubmed.get_paper(Identifier(kind=IdKind.DOI, value="10.1/x"))
    await h.aclose()


async def test_not_found_returns_none() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    url = f"{ESUMMARY}?tool=paperz&retmode=json&db=pubmed&id=999999999"
    empty: dict[str, Any] = {"result": {"uids": []}}
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(200, json=empty)}):
        assert await pubmed.get_paper(Identifier(kind=IdKind.PMID, value="999999999")) is None
    await h.aclose()


async def test_a_pmid_without_efetch_record_has_no_abstract() -> None:
    """esummary knows the PMID but efetch returns nothing for it: the paper comes back with
    ``abstract`` and ``references`` as None (never a placeholder value), for the single and the
    batch lookup alike."""
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    pmid = "11111111"
    summary: dict[str, Any] = {
        "result": {"uids": [pmid], pmid: {"uid": pmid, "title": "A paper with no abstract"}}
    }
    esummary_url = f"{ESUMMARY}?tool=paperz&retmode=json&db=pubmed&id={pmid}"
    efetch_url = f"{EFETCH}?tool=paperz&retmode=xml&db=pubmed&id={pmid}"
    extra = {
        key_for("GET", esummary_url): httpx.Response(200, json=summary),
        key_for("GET", efetch_url): httpx.Response(404),
    }
    identifier = Identifier(kind=IdKind.PMID, value=pmid)
    with mocked_sources([], extra=extra):
        single = await pubmed.get_paper(identifier)
        batch = await pubmed.get_papers([identifier])
    for paper in (single, batch[0]):
        assert paper is not None
        assert paper.title == "A paper with no abstract"
        assert paper.abstract is None
        assert paper.references is None
    await h.aclose()


async def test_get_references_from_efetch() -> None:
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    with mocked_sources([SourceName.PUBMED]):
        refs = await pubmed.get_references(PMID)
    assert refs is not None and len(refs) == 62
    assert any(r.raw or r.title for r in refs)
    await h.aclose()
