"""Private-fixtures tests: replay the *real* recorded Semantic Scholar and Europe PMC
responses (``tests/fixtures_private/``, absent from the public export) through the real clients
and check the generic invariants — parses without exceptions, identifiers normalized, counts
consistent with the response body, batch order preserved, elided/embedded reference lists.

The same behaviours are covered on the public synthetic fixtures by
``tests/test_sources_semantic_scholar.py``, ``tests/test_sources_pubmed.py`` and
``tests/test_mock_sources.py``, so the public suite stays complete without these files.
"""

import json
from typing import Any

import pytest

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind
from paperz.sources.pubmed import EUROPEPMC_BASE_URL, PubMedClient
from paperz.sources.semantic_scholar import DEFAULT_BATCH_SIZE, SemanticScholarClient
from tests import fixture_support
from tests.fixture_support import PRIVATE_FIXTURES_DIR, Harness, mocked_sources

pytestmark = pytest.mark.private_fixtures

ATTENTION = Identifier(kind=IdKind.ARXIV, value="1706.03762")
NATURE12373 = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
NATURE09634 = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")
BERT = Identifier(kind=IdKind.ARXIV, value="1810.04805")
S2_BASE = "https://api.semanticscholar.org/graph/v1"


@pytest.fixture
def private_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the fixture index at the private recordings for the duration of the test."""
    monkeypatch.setattr(fixture_support, "FIXTURES_DIR", PRIVATE_FIXTURES_DIR)


def _envelope(name_needle: str) -> dict[str, Any]:
    matches = sorted(PRIVATE_FIXTURES_DIR.glob(f"s2/*{name_needle}*.json"))
    assert len(matches) == 1, f"private s2 envelope *{name_needle}* not found"
    envelope: dict[str, Any] = json.loads(matches[0].read_text())
    return envelope


def _body(envelope: dict[str, Any]) -> Any:
    body: Any = json.loads(envelope["response"]["body"])
    return body


def _make_s2(h: Harness) -> SemanticScholarClient:
    return SemanticScholarClient(h.source_http(SourceName.S2), batch_size=DEFAULT_BATCH_SIZE)


async def test_recorded_get_paper_parses_and_normalizes_ids(
    private_fixtures: None,
) -> None:
    h = Harness()
    s2 = _make_s2(h)
    with mocked_sources([SourceName.S2]):
        paper = await s2.get_paper(ATTENTION)
    body = _body(_envelope("arXiv_1706_03762_fields"))
    assert paper is not None
    assert paper.source == SourceName.S2
    assert paper.ids.arxiv_id == "1706.03762"  # normalized from the request id
    assert paper.ids.s2_id == body["paperId"]
    assert paper.ids.s2_id is not None and len(paper.ids.s2_id) == 40
    assert paper.ids.doi == body["externalIds"]["DOI"].lower()
    assert paper.title == body["title"]
    assert paper.year == body["year"]
    assert paper.reference_count == body["referenceCount"]
    assert [a.name for a in paper.authors] == [a["name"] for a in body["authors"]]
    assert all(a.s2_author_id for a in paper.authors)
    assert paper.abstract == body["abstract"]
    assert paper.landing_url == body["url"]
    assert paper.publication_date is not None and str(paper.publication_date)[:4] == str(
        body["publicationDate"][:4]
    )
    if body["openAccessPdf"]["url"]:
        assert paper.pdf_candidates and paper.pdf_candidates[0].url == body["openAccessPdf"]["url"]
    await h.aclose()


async def test_recorded_doi_papers_carry_normalized_external_ids(
    private_fixtures: None,
) -> None:
    h = Harness()
    s2 = _make_s2(h)
    with mocked_sources([SourceName.S2]):
        thermometry = await s2.get_paper(NATURE12373)
        hourglass = await s2.get_paper(NATURE09634)
    for paper, needle in ((thermometry, "nature12373_fields"), (hourglass, "nature09634_fields")):
        body = _body(_envelope(needle))
        assert paper is not None
        assert paper.ids.doi == body["externalIds"]["DOI"].lower()
        assert paper.ids.s2_id == body["paperId"]
        assert paper.title == body["title"] and paper.year == body["year"]
        assert paper.reference_count == body["referenceCount"]
        # S2 reports PubMedCentral as the bare number; the client normalizes it to PMC...
        pmc = body["externalIds"].get("PubMedCentral")
        if pmc is not None:
            assert paper.ids.pmcid == f"PMC{pmc}"
        pmid = body["externalIds"].get("PubMed")
        if pmid is not None:
            assert paper.ids.pmid == pmid
        assert paper.abstract == body["abstract"]  # None when elided by the publisher
    await h.aclose()


async def test_recorded_references_match_the_response_entry_by_entry(
    private_fixtures: None,
) -> None:
    h = Harness()
    s2 = _make_s2(h)
    cases = ((BERT, "arXiv_1810_04805_references"), (ATTENTION, "arXiv_1706_03762_references"))
    for identifier, needle in cases:
        with mocked_sources([SourceName.S2]):
            refs = await s2.get_references(identifier)
        body = _body(_envelope(needle))
        assert refs is not None
        assert len(refs) == len(body["data"])  # count consistent with the response
        for ref, item in zip(refs, body["data"], strict=True):
            cited = item["citedPaper"]
            assert ref.title == cited["title"]
            assert ref.year == cited["year"]
            assert ref.authors == [a["name"] for a in cited["authors"]]
            assert ref.contexts == (item.get("contexts") or [])
            assert ref.intents == (item.get("intents") or [])
            assert ref.is_influential == item["isInfluential"]
            ext = cited.get("externalIds") or {}
            if cited.get("paperId"):
                assert ref.ids.s2_id == cited["paperId"]
            if ext.get("DOI"):
                assert ref.ids.doi == ext["DOI"].lower()
        assert any(not r.ids.is_empty() for r in refs)
    await h.aclose()


async def test_recorded_batch_preserves_request_order_and_reference_lists(
    private_fixtures: None,
) -> None:
    h = Harness()
    s2 = _make_s2(h)
    with mocked_sources([SourceName.S2]):
        papers = await s2.get_papers([NATURE12373, ATTENTION])
    plain = _body(_envelope("batch_fields_title_2Cauthors_2Cyear_2Cvenue_2C_181de166"))
    with_refs = _body(_envelope("batch_fields_title_2Cauthors_2Cyear_2Cvenue_2C_bc43d3b4"))
    assert [p is not None for p in papers] == [True, True]
    assert papers[0] is not None and papers[0].ids.doi == "10.1038/nature12373"
    assert papers[1] is not None and papers[1].ids.arxiv_id == "1706.03762"
    # The plain batch carries no embedded references; the references.* one embeds them, with the
    # first entry elided (null -> []) and the second's list parsed in order.
    assert [p.title for p in papers if p is not None] == [e["title"] for e in plain]
    assert papers[0].references == []  # elided null
    assert papers[1].references is not None
    embedded = with_refs[1]["references"]
    assert [r.title for r in papers[1].references] == [e["title"] for e in embedded]
    assert all(not r.contexts and not r.intents for r in papers[1].references)  # not in batch
    await h.aclose()


async def test_recorded_europepmc_search_yields_the_oa_pdf_candidate(
    private_fixtures: None,
) -> None:
    """The real Europe PMC search response: the PMC7102627 record is OA and its Europe_PMC pdf
    render URL is the candidate the client returns."""
    h = Harness()
    pubmed = PubMedClient(h.source_http(SourceName.PUBMED))
    with mocked_sources([SourceName.PUBMED]):
        candidate = await pubmed.pmc_oa_pdf("PMC7102627")
    envelope_matches = sorted(PRIVATE_FIXTURES_DIR.glob("pubmed/*europepmc*search*.json"))
    assert len(envelope_matches) == 1
    body = json.loads(json.loads(envelope_matches[0].read_text())["response"]["body"])
    record = next(r for r in body["resultList"]["result"] if r.get("pmcid") == "PMC7102627")
    expected = next(
        u["url"]
        for u in record["fullTextUrlList"]["fullTextUrl"]
        if u.get("documentStyle") == "pdf" and u.get("site") == "Europe_PMC"
    )
    assert candidate is not None
    assert candidate.source == SourceName.PUBMED
    assert candidate.url == expected == "https://europepmc.org/articles/PMC7102627?pdf=render"
    # The recorded request is the one the client issues (query = bare PMC number).
    request_url = json.loads(envelope_matches[0].read_text())["request"]["url"]
    assert request_url == f"{EUROPEPMC_BASE_URL}/search?query=7102627&format=json&resultType=core"
    await h.aclose()
