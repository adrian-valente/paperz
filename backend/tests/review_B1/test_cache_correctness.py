"""B1 review: per-identifier cache correctness in the S2 client (no database needed).

Focus areas from the review brief: reference-only entries vs full entries, staleness/TTL,
cache keys free of secrets, and the interaction between the S2 per-identifier cache and the
generic HTTP response cache (both live in the same ``CacheRepo``).
"""

import json
from typing import Any

import httpx
from pydantic import SecretStr

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceError,
    SourceUnavailable,
)
from paperz.core.ratelimit import CACHE_TTL_S
from paperz.sources.semantic_scholar import BATCH_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

S2_BASE = "https://api.semanticscholar.org/graph/v1"
BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"
S2_HOST = "api.semanticscholar.org"

DOI_A = "10.9999/review-a"
DOI_B = "10.9999/review-b"
S2_B = "b" * 40


def paper_obj(
    doi: str, paper_id: str, *, references: Any = None, with_oa_pdf: bool = True
) -> dict[str, Any]:
    obj: dict[str, Any] = {
        "paperId": paper_id,
        "externalIds": {"DOI": doi},
        "title": f"Paper {doi}",
        "authors": [{"name": "A. Author", "authorId": "1"}],
        "year": 2020,
        "venue": "Venue",
        "abstract": "abstract",
        "url": f"https://www.semanticscholar.org/paper/{paper_id}",
        "referenceCount": 1 if references else 0,
    }
    if with_oa_pdf:
        obj["openAccessPdf"] = {"url": f"https://oa.example.com/{paper_id}.pdf", "license": "cc-by"}
    if references is not None:
        obj["references"] = references
    return obj


def batch_handler(papers_by_id: dict[str, Any], seen: list[httpx.Request]) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        return httpx.Response(200, json=[papers_by_id.get(i) for i in body["ids"]], request=request)

    return handler


def make_client(h: Harness, **kwargs: Any) -> SemanticScholarClient:
    return SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache, **kwargs)


def s2_seen(seen: list[httpx.Request]) -> list[httpx.Request]:
    return [r for r in seen if r.url.host == S2_HOST]


async def test_stub_must_not_overwrite_full_entry_cached_earlier_in_same_batch() -> None:
    """A's embedded reference list contains B. When the batch chunk is ordered [B, A], the
    client stores B's full record first and then A's reference-only stub for B — the stub must
    not downgrade B's full cache entry (else B's resolve re-batches and the PDF-candidate
    provider loses B's cached openAccessPdf)."""
    h = Harness()
    s2 = make_client(h)
    paper_b = paper_obj(DOI_B, S2_B, references=[])
    paper_a = paper_obj(
        DOI_A,
        "a" * 40,
        references=[
            {"paperId": S2_B, "externalIds": {"DOI": DOI_B}, "title": "Paper B", "year": 2020}
        ],
    )
    papers_by_id = {f"DOI:{DOI_B}": paper_b, f"DOI:{DOI_A}": paper_a}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        # B first, then its citing paper A: A's ref-stub for B is stored after B's full record.
        await s2.get_papers(
            [Identifier(kind=IdKind.DOI, value=DOI_B), Identifier(kind=IdKind.DOI, value=DOI_A)]
        )

    seen.clear()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        # B must now be served from the cache as a FULL record (references present): no HTTP.
        again = await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
        cached = await s2.cached_paper(ExternalIds(doi=DOI_B, s2_id=S2_B))
    assert s2_seen(seen) == [], f"B was re-fetched over HTTP: {[str(r.url) for r in s2_seen(seen)]}"
    assert again[0] is not None and again[0].references is not None
    assert cached is not None and cached.references is not None, (
        "cached_paper returned the reference-only stub, losing the reference list and openAccessPdf"
    )
    assert cached is not None and cached.pdf_candidates, "stub has no pdf candidates: OA pdf lost"
    await h.aclose()


async def test_reference_stub_overwrites_full_entry_across_batch_order() -> None:
    """Same scenario, chunk ordered [A, B]: B's full record is stored after the stub, so this
    direction works — demonstrating the defect is order-dependent (see the [B, A] test)."""
    h = Harness()
    s2 = make_client(h)
    paper_b = paper_obj(DOI_B, S2_B, references=[])
    paper_a = paper_obj(
        DOI_A,
        "a" * 40,
        references=[{"paperId": S2_B, "externalIds": {"DOI": DOI_B}, "title": "Paper B"}],
    )
    papers_by_id = {f"DOI:{DOI_B}": paper_b, f"DOI:{DOI_A}": paper_a}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        await s2.get_papers(
            [Identifier(kind=IdKind.DOI, value=DOI_A), Identifier(kind=IdKind.DOI, value=DOI_B)]
        )
    seen.clear()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        again = await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
    assert s2_seen(seen) == []
    assert again[0] is not None and again[0].references is not None
    await h.aclose()


async def test_elided_null_references_trigger_the_references_fallback() -> None:
    """A batch entry with ``"references": null`` (S2 elides the list) must not be cached as a
    full record with an empty reference list: sprint 1 fetched the list via
    ``GET /paper/{id}/references`` in that case. ``get_references`` should hit the endpoint once
    (and cache the result), not return [] from the paper cache without any HTTP."""
    h = Harness()
    s2 = make_client(h)
    elided = paper_obj(DOI_B, S2_B, references=None)
    elided["references"] = None  # elided by S2
    papers_by_id = {f"DOI:{DOI_B}": elided}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        papers = await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
    assert papers[0] is not None and papers[0].references == []  # robust parsing: no crash

    seen.clear()
    from paperz.sources.semantic_scholar import REFERENCE_FIELDS

    refs_url = f"{S2_BASE}/paper/DOI:{DOI_B}/references"
    refs_key = key_for("GET", f"{refs_url}?fields={REFERENCE_FIELDS}&limit=100&offset=0")

    def refs_handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "citedPaper": {"paperId": "c" * 40, "externalIds": {"DOI": "10.9999/c"}},
                        "contexts": ["ctx"],
                        "intents": ["background"],
                    }
                ]
            },
            request=request,
        )

    with mocked_sources(
        [],
        extra={
            key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen),
            refs_key: refs_handler,
        },
    ):
        refs = await s2.get_references(Identifier(kind=IdKind.DOI, value=DOI_B))
    endpoint_calls = [r for r in s2_seen(seen) if "/references" in r.url.path]
    assert len(endpoint_calls) == 1, (
        "elided (null) references never triggered the /references fallback: "
        f"{len(endpoint_calls)} calls"
    )
    assert refs is not None and len(refs) == 1 and refs[0].ids.doi == "10.9999/c"
    await h.aclose()


async def test_per_identifier_cache_expires_after_the_s2_ttl() -> None:
    """Staleness: after ``CACHE_TTL_S[S2]`` the per-identifier entries must be re-fetched."""
    h = Harness()
    s2 = make_client(h)
    obj = paper_obj(DOI_B, S2_B, references=[])
    papers_by_id = {f"DOI:{DOI_B}": obj}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
        assert len(s2_seen(seen)) == 1
        seen.clear()
        await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
        assert s2_seen(seen) == [], "fresh entry should be served from cache"
        h.clock.advance(CACHE_TTL_S[SourceName.S2] + 1)
        await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
        assert len(s2_seen(seen)) == 1, "entry must be re-fetched after the TTL"
    await h.aclose()


async def test_api_key_is_header_only_never_in_urls_or_cache_keys_and_no_keyless_fallback() -> None:
    """Licence §13.1: the key travels only in the ``x-api-key`` header; cache keys (both the
    HTTP response cache and the per-identifier cache) never contain it; a 401/403 is a
    permanent error with no keyless retry."""
    secret = "sk-review-secret-123"
    h = Harness()
    s2 = SemanticScholarClient(
        h.source_http(SourceName.S2), api_key=SecretStr(secret), cache=h.cache
    )
    obj = paper_obj(DOI_B, S2_B, references=[])
    papers_by_id = {f"DOI:{DOI_B}": obj}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
    assert len(s2_seen(seen)) == 1
    request = s2_seen(seen)[0]
    assert request.headers.get("x-api-key") == secret
    assert secret not in str(request.url)
    cache_keys = list(h.cache._data.keys())  # type: ignore[attr-defined]
    assert cache_keys, "expected cache entries"
    assert all(secret not in key for key in cache_keys), "api key leaked into a cache key"

    # 401: permanent SourceError, and no second (keyless) request.
    h2 = Harness()
    s2_401 = SemanticScholarClient(
        h2.source_http(SourceName.S2), api_key=SecretStr(secret), cache=h2.cache
    )
    seen2: list[httpx.Request] = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        seen2.append(request)
        return httpx.Response(401, json={"error": "bad key"}, request=request)

    with mocked_sources([], extra={key_for("POST", BATCH_URL): forbidden}):
        try:
            await s2_401.get_papers([Identifier(kind=IdKind.DOI, value=DOI_B)])
        except SourceError as exc:
            assert not isinstance(exc, SourceUnavailable), "401 must be permanent, not a defer"
        else:
            raise AssertionError("expected SourceError on 401")
    assert len(s2_seen(seen2)) == 1, "the client must not retry keyless after a 401"
    assert s2_seen(seen2)[0].headers.get("x-api-key") == secret
    await h.aclose()
    await h2.aclose()


async def test_several_ids_of_the_same_paper_in_one_batch_stay_aligned() -> None:
    """Sending multiple ids of one paper in a chunk: S2 answers one entry per requested id,
    positionally — results must map back to the right input index and be cached under all ids."""
    h = Harness()
    s2 = make_client(h)
    obj = paper_obj(DOI_B, S2_B, references=[])
    obj["externalIds"] = {"DOI": DOI_B, "ArXiv": "2101.00001"}
    papers_by_id = {f"DOI:{DOI_B}": obj, "arXiv:2101.00001": obj, S2_B: obj}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        results = await s2.get_papers(
            [
                Identifier(kind=IdKind.DOI, value=DOI_B),
                Identifier(kind=IdKind.ARXIV, value="2101.00001"),
                Identifier(kind=IdKind.S2, value=S2_B),
            ]
        )
    assert len(s2_seen(seen)) == 1
    assert all(r is not None and r.ids.s2_id == S2_B for r in results)
    seen.clear()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        again = await s2.get_papers([Identifier(kind=IdKind.ARXIV, value="2101.00001")])
        by_s2 = await s2.get_paper(Identifier(kind=IdKind.S2, value=S2_B))
    assert s2_seen(seen) == [], "all ids of the paper should now be cached"
    assert again[0] is not None and by_s2 is not None and by_s2.ids.doi == DOI_B
    await h.aclose()


async def test_cached_paper_prefers_a_full_entry_over_a_stub_across_ids() -> None:
    """``cached_paper`` scans all ids and must return the full record when any id has one."""
    h = Harness()
    s2 = make_client(h)
    paper_b = paper_obj(DOI_B, S2_B, references=[])
    paper_a = paper_obj(
        DOI_A,
        "a" * 40,
        references=[{"paperId": S2_B, "externalIds": {"DOI": DOI_B}, "title": "Paper B"}],
    )
    papers_by_id = {f"DOI:{DOI_B}": paper_b, S2_B: paper_b, f"DOI:{DOI_A}": paper_a}
    seen: list[httpx.Request] = []
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        await s2.get_papers([Identifier(kind=IdKind.DOI, value=DOI_A)])
    # Only the stub for B is cached (A was fetched, B only as A's reference).
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        stub_only = await s2.cached_paper(ExternalIds(doi=DOI_B))
    assert stub_only is not None and stub_only.references is None  # reference-only entry
    assert stub_only.pdf_candidates == []  # no openAccessPdf on a stub (documents the edge)
    # Now cache B's full record under its S2 id only; cached_paper must prefer it over the stub.
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        await s2.get_papers([Identifier(kind=IdKind.S2, value=S2_B)])
    seen.clear()
    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch_handler(papers_by_id, seen)}):
        full = await s2.cached_paper(ExternalIds(doi=DOI_B, s2_id=S2_B))
    assert full is not None and full.references is not None and full.pdf_candidates
    assert s2_seen(seen) == []
    await h.aclose()
