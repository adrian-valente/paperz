"""Semantic Scholar client tests against the recorded fixtures (tests/fixtures/s2)."""

from typing import Any

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import Identifier, IdKind, SourceClient
from paperz.sources.semantic_scholar import PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

ATTENTION = Identifier(kind=IdKind.ARXIV, value="1706.03762")
NATURE12373 = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
BERT = Identifier(kind=IdKind.ARXIV, value="1810.04805")
S2_BASE = "https://api.semanticscholar.org/graph/v1"


def make_client(h: Harness) -> SemanticScholarClient:
    client: SourceClient = SemanticScholarClient(h.source_http(SourceName.S2))
    assert isinstance(client, SemanticScholarClient)
    return client


async def test_get_paper_by_arxiv_id() -> None:
    h = Harness()
    s2 = make_client(h)
    with mocked_sources([SourceName.S2]):
        paper = await s2.get_paper(ATTENTION)
    assert paper is not None
    assert paper.source == SourceName.S2
    assert paper.ids.arxiv_id == "1706.03762"
    assert paper.title and "Attention" in paper.title
    assert paper.year == 2017
    assert paper.publication_date is not None and paper.publication_date.year == 2017
    assert paper.authors and paper.authors[0].name == "Ashish Vaswani"
    assert all(a.s2_author_id for a in paper.authors)
    assert paper.abstract and "sequence transduction" in paper.abstract.lower()
    assert paper.landing_url and "semanticscholar.org" in paper.landing_url
    assert paper.pdf_candidates and paper.pdf_candidates[0].url == (
        "https://arxiv.org/pdf/1706.03762"
    )
    assert paper.pdf_candidates[0].source == SourceName.S2
    await h.aclose()


async def test_get_paper_by_doi_carries_all_external_ids() -> None:
    h = Harness()
    s2 = make_client(h)
    with mocked_sources([SourceName.S2]):
        paper = await s2.get_paper(NATURE12373)
    assert paper is not None
    assert paper.ids.doi == "10.1038/nature12373"
    assert paper.ids.arxiv_id == "1304.1068"
    assert paper.ids.pmid == "23903748"
    assert paper.ids.pmcid == "PMC4221854"  # S2 reports PubMedCentral as the bare number
    assert paper.ids.s2_id and len(paper.ids.s2_id) == 40
    assert paper.title == "Nanometer scale thermometry in a living cell"
    assert paper.year == 2013
    assert paper.venue == "Nature"
    assert paper.reference_count == 41
    assert paper.pdf_candidates and "PMC4221854" in paper.pdf_candidates[0].url
    await h.aclose()


async def test_get_paper_not_found_returns_none() -> None:
    h = Harness()
    s2 = make_client(h)
    url = f"{S2_BASE}/paper/DOI:10.9999/missing?fields={PAPER_FIELDS}"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(404, json={})}):
        assert await s2.get_paper(Identifier(kind=IdKind.DOI, value="10.9999/missing")) is None
    await h.aclose()


async def test_batch_lookup_preserves_order() -> None:
    h = Harness()
    s2 = make_client(h)
    with mocked_sources([SourceName.S2]):
        papers = await s2.get_papers([NATURE12373, ATTENTION])
    assert [p is not None for p in papers] == [True, True]
    assert papers[0] is not None and papers[0].ids.doi == "10.1038/nature12373"
    assert papers[1] is not None and papers[1].ids.arxiv_id == "1706.03762"
    await h.aclose()


async def test_references_of_paper_with_40_plus_refs() -> None:
    h = Harness()
    s2 = make_client(h)
    with mocked_sources([SourceName.S2]):
        refs = await s2.get_references(BERT)
    assert refs is not None and len(refs) >= 40
    with_ids = [r for r in refs if not r.ids.is_empty()]
    assert with_ids  # most references resolve to an external id
    assert any(r.ids.s2_id for r in refs)
    assert any(r.ids.doi for r in refs)
    await h.aclose()


async def test_references_include_contexts_and_intents() -> None:
    h = Harness()
    s2 = make_client(h)
    with mocked_sources([SourceName.S2]):
        refs = await s2.get_references(ATTENTION)
    assert refs is not None and len(refs) >= 30
    assert any(r.contexts for r in refs)
    assert any(r.intents for r in refs)
    assert any(r.is_influential for r in refs)
    await h.aclose()


async def test_references_pagination_follows_offset() -> None:
    h = Harness()
    s2 = make_client(h)
    refs_url = f"{S2_BASE}/paper/arXiv:1810.04805/references"

    def page(offset: int, n: int) -> dict[str, Any]:
        return {
            "data": [
                {
                    "paperId": f"{'a' * 39}{i}",
                    "title": f"ref {i}",
                    "authors": [{"name": "Doe J"}],
                    "year": 2020,
                    "externalIds": {"DOI": f"10.1/ref{i}"},
                    "contexts": ["c"],
                    "intents": ["background"],
                    "isInfluential": False,
                }
                for i in range(offset, offset + n)
            ]
        }

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        n = 100 if offset == 0 else 5  # first page full, second page partial -> stop
        return httpx.Response(200, json=page(offset, n), request=request)

    extra = {
        key_for("GET", f"{refs_url}?fields=x&limit=100&offset=0"): handler,
    }
    # keys must match exactly what the client sends; build them from the real params:
    from paperz.sources.semantic_scholar import REFERENCE_FIELDS

    extra = {
        key_for(
            "GET",
            f"{refs_url}?fields={REFERENCE_FIELDS}&limit=100&offset=0",
        ): handler,
        key_for(
            "GET",
            f"{refs_url}?fields={REFERENCE_FIELDS}&limit=100&offset=100",
        ): handler,
    }
    with mocked_sources([], extra=extra):
        refs = await s2.get_references(BERT)
    assert refs is not None and len(refs) == 105
    assert refs[0].ids.doi == "10.1/ref0"
    assert refs[-1].ids.doi == "10.1/ref104"
    await h.aclose()


async def test_supports_all_id_kinds() -> None:
    h = Harness()
    s2 = make_client(h)
    for kind in (IdKind.DOI, IdKind.ARXIV, IdKind.S2, IdKind.PMID, IdKind.PMCID):
        assert s2.supports(Identifier(kind=kind, value="x"))
    await h.aclose()
