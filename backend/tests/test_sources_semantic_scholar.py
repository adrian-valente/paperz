"""Semantic Scholar client tests against the recorded fixtures (tests/fixtures/s2).

B1 additions: batch lookups with embedded references (chunked), robustness to ``null``
references/entries, the per-identifier ``SourcePaper`` cache, and the ``/references`` fallback.
"""

import json
from typing import Any

import httpx

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import ExternalIds, Identifier, IdKind, SourceClient
from paperz.sources.semantic_scholar import (
    BATCH_FIELDS,
    BATCH_MAX_IDS,
    DEFAULT_BATCH_SIZE,
    PAPER_FIELDS,
    SemanticScholarClient,
)
from tests.fixture_support import Harness, key_for, mocked_sources

ATTENTION = Identifier(kind=IdKind.ARXIV, value="1706.03762")
NATURE12373 = Identifier(kind=IdKind.DOI, value="10.1038/nature12373")
BERT = Identifier(kind=IdKind.ARXIV, value="1810.04805")
S2_BASE = "https://api.semanticscholar.org/graph/v1"


def make_client(
    h: Harness, *, cache: bool = False, batch_size: int = DEFAULT_BATCH_SIZE
) -> SemanticScholarClient:
    kwargs: dict[str, Any] = {"batch_size": batch_size}
    if cache:
        kwargs["cache"] = h.cache
    client: SourceClient = SemanticScholarClient(h.source_http(SourceName.S2), **kwargs)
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
    assert paper.reference_count == 43  # invented count in the synthetic fixture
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


# --- B1: batch with embedded references -------------------------------------------


BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"


def per_id_batch_handler(papers_by_id: dict[str, Any], seen: list[httpx.Request]) -> Any:
    """A respx handler answering ``POST /paper/batch`` per requested id (the recorded batch
    fixtures are static, so variable-length requests need a callable)."""

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        return httpx.Response(200, json=[papers_by_id.get(i) for i in body["ids"]], request=request)

    return handler


async def test_batch_lookup_embeds_references_without_extra_requests() -> None:
    """The derived batch fixture (references.* fields) carries the reference list embedded; the
    client parses it and makes exactly one request for the two recorded ids."""
    h = Harness()
    s2 = make_client(h)
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.S2], inspect=seen.append):
        papers = await s2.get_papers([NATURE12373, ATTENTION])
    s2_requests = [r for r in seen if r.url.host == "api.semanticscholar.org"]
    assert len(s2_requests) == 1
    assert s2_requests[0].method == "POST" and s2_requests[0].url.path == "/graph/v1/paper/batch"
    assert papers[0] is not None and papers[0].ids.doi == "10.1038/nature12373"
    assert papers[1] is not None and papers[1].ids.arxiv_id == "1706.03762"
    # nature12373's embedded references were elided (null) -> [] ; attention's are embedded.
    assert papers[0].references == []
    assert papers[1].references is not None and len(papers[1].references) >= 30
    assert papers[1].references is not None
    ref = papers[1].references[0]
    assert ref.ids.s2_id and (ref.ids.doi or ref.ids.arxiv_id)
    # Embedded references carry no contexts/intents (those only exist on /references).
    assert all(not r.contexts and not r.intents for r in papers[1].references)
    await h.aclose()


async def test_batch_is_chunked_to_batch_size() -> None:
    """More ids than ``batch_size`` produce ceil(n / batch_size) POST /paper/batch requests."""
    h = Harness()
    s2 = make_client(h, batch_size=2)
    ids = [Identifier(kind=IdKind.DOI, value=f"10.9999/chunk{i}") for i in range(5)]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(200, json=[None] * len(body["ids"]), request=request)

    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): handler}):
        results = await s2.get_papers(ids)
    batch_requests = [r for r in seen if r.url.path == "/graph/v1/paper/batch"]
    assert len(batch_requests) == 3  # ceil(5 / 2)
    assert [len(json.loads(r.content)["ids"]) for r in batch_requests] == [2, 2, 1]
    assert results == [None] * 5  # null entries for unknown ids
    await h.aclose()


async def test_batch_size_is_clamped_to_the_s2_max() -> None:
    h = Harness()
    s2 = make_client(h, batch_size=10_000)
    assert s2.batch_size == BATCH_MAX_IDS
    await h.aclose()


async def test_batch_treats_null_references_and_null_entries_as_empty() -> None:
    h = Harness()
    s2 = make_client(h)
    elided = {"paperId": "a" * 40, "externalIds": {"DOI": "10.9999/elided"}, "references": None}
    unknown = None
    known = {
        "paperId": "b" * 40,
        "externalIds": {"DOI": "10.9999/known"},
        "title": "Known",
        "references": [{"paperId": "c" * 40, "externalIds": {"DOI": "10.9999/ref"}}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[elided, unknown, known], request=request)

    with mocked_sources([], extra={key_for("POST", BATCH_URL): handler}):
        papers = await s2.get_papers(
            [
                Identifier(kind=IdKind.DOI, value="10.9999/elided"),
                Identifier(kind=IdKind.DOI, value="10.9999/unknown"),
                Identifier(kind=IdKind.DOI, value="10.9999/known"),
            ]
        )
    assert papers[0] is not None and papers[0].references == []  # elided -> []
    assert papers[1] is None  # unknown id -> None, no exception
    assert papers[2] is not None and papers[2].references is not None
    assert papers[2].references[0].ids.doi == "10.9999/ref"
    await h.aclose()


# --- B1: per-identifier cache -------------------------------------------------------


async def test_get_papers_stores_results_under_all_ids_and_reference_ids() -> None:
    h = Harness()
    s2 = make_client(h, cache=True)
    with mocked_sources([SourceName.S2]):
        papers = await s2.get_papers([NATURE12373, ATTENTION])
    assert papers[1] is not None
    attention = papers[1]
    # Served from the cache now: no HTTP at all, by any of the paper's ids.
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.S2], inspect=seen.append):
        again = await s2.get_papers(
            [ATTENTION, Identifier(kind=IdKind.DOI, value=attention.ids.doi or "")]
        )
        by_s2 = await s2.get_paper(Identifier(kind=IdKind.S2, value=attention.ids.s2_id or ""))
        refs = await s2.get_references(ATTENTION)
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []
    assert again[0] == attention and again[1] == attention
    assert by_s2 == attention
    assert refs == attention.references  # embedded list served from the cache
    # Each embedded reference is cached under its own ids as a reference-only entry.
    assert attention.references is not None
    ref = attention.references[0]
    assert ref.ids.s2_id
    with mocked_sources([SourceName.S2], inspect=seen.append):
        ref_paper = await s2.get_paper(Identifier(kind=IdKind.S2, value=ref.ids.s2_id))
    assert ref_paper is not None and ref_paper.title == ref.title
    assert ref_paper.references is None  # reference-only entry: its own list is not known
    # ... but get_papers upgrades it to a full record (one batch call for the ref's id).
    ref_full: dict[str, Any] = {
        "paperId": ref.ids.s2_id,
        "externalIds": {"DOI": f"10.9999/ref-{ref.ids.s2_id[:8]}"},
        "title": ref.title,
        "references": [],
    }
    with mocked_sources(
        [],
        extra={key_for("POST", BATCH_URL): per_id_batch_handler({ref.ids.s2_id: ref_full}, seen)},
    ):
        upgraded = await s2.get_papers([Identifier(kind=IdKind.S2, value=ref.ids.s2_id)])
    batch_calls = [r for r in seen if r.url.host == "api.semanticscholar.org"]
    assert len(batch_calls) == 1
    assert upgraded[0] is not None and upgraded[0].references == []
    await h.aclose()


async def test_cached_paper_is_a_pure_cache_read() -> None:
    h = Harness()
    s2 = make_client(h, cache=True)
    with mocked_sources([SourceName.S2]):
        await s2.get_papers([NATURE12373, ATTENTION])
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.S2], inspect=seen.append):
        cached = await s2.cached_paper(ExternalIds(arxiv_id="1706.03762"))
    assert cached is not None and cached.ids.arxiv_id == "1706.03762"
    assert cached.pdf_candidates  # openAccessPdf available without any HTTP
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []
    # Unknown ids: cache miss, still no HTTP.
    with mocked_sources([SourceName.S2], inspect=seen.append):
        assert await s2.cached_paper(ExternalIds(doi="10.9999/none")) is None
    await h.aclose()


async def test_get_references_falls_back_to_the_endpoint_and_caches() -> None:
    """A paper cached without a reference list (single GET) makes ``get_references`` use the
    ``/references`` endpoint once, then serve from the cache."""
    h = Harness()
    s2 = make_client(h, cache=True)
    with mocked_sources([SourceName.S2]):
        paper = await s2.get_paper(ATTENTION)  # single GET: no embedded references
    assert paper is not None and paper.references is None
    seen: list[httpx.Request] = []
    with mocked_sources([SourceName.S2], inspect=seen.append):
        refs = await s2.get_references(ATTENTION)
    assert refs is not None and len(refs) >= 30
    assert any(r.contexts for r in refs)  # the endpoint still provides contexts/intents
    endpoint_calls = [r for r in seen if "/references" in r.url.path]
    assert len(endpoint_calls) == 1
    with mocked_sources([SourceName.S2], inspect=seen.append):
        again = await s2.get_references(ATTENTION)
    assert again == refs
    assert len([r for r in seen if "/references" in r.url.path]) == 1  # second call cached
    await h.aclose()


async def test_get_references_treats_non_list_payload_as_empty() -> None:
    """The live-run failure (``SourceError: references: malformed response``): a 200 with a
    non-list ``data`` payload is treated as "no references" instead of failing."""
    h = Harness()
    s2 = make_client(h)
    refs_url = f"{S2_BASE}/paper/arXiv:1810.04805/references"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": "weird"}, request=request)

    from paperz.sources.semantic_scholar import REFERENCE_FIELDS

    extra = {
        key_for("GET", f"{refs_url}?fields={REFERENCE_FIELDS}&limit=100&offset=0"): handler,
    }
    with mocked_sources([], extra=extra):
        refs = await s2.get_references(BERT)
    assert refs == []
    await h.aclose()
