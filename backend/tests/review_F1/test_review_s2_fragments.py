"""Adversarial review of F1's S2 400 handling and fragment stripping.

Focus areas from the review task:
- S2 400 "No valid paper ids given" detection robustness (what exactly is matched) and negative
  caching (can a valid id in a mixed batch get poisoned? does a negative entry self-heal?);
- fragment stripping for URLs whose fragment carries id-like text (landing-page fetch, slug
  phrase, known-host identifier parsing).
"""

from typing import Any

import httpx
import pytest
import respx

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    Identifier,
    IdKind,
    SourceError,
    UnresolvedUrl,
)
from paperz.core.settings import Settings
from paperz.pipeline.identifiers import parse_identifier
from paperz.pipeline.resolve_url import resolve_landing_page, slug_title_phrase
from paperz.sources.semantic_scholar import BATCH_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

S2_BASE = "https://api.semanticscholar.org/graph/v1"
BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"

UNKNOWN_DOI = Identifier(kind=IdKind.DOI, value="10.9999/unknown-1")
KNOWN_DOI = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")


def no_valid_ids(message: str = "No valid paper ids given") -> httpx.Response:
    return httpx.Response(400, json={"error": message})


def paper_response(doi: str, title: str = "A known paper") -> httpx.Response:
    return httpx.Response(
        200,
        json=[
            {
                "paperId": "0" * 40,
                "title": title,
                "externalIds": {"DOI": doi},
                "references": [],
            }
        ],
    )


def make_s2(h: Harness, *, cache: bool = False) -> SemanticScholarClient:
    kwargs: dict[str, Any] = {"cache": h.cache} if cache else {}
    return SemanticScholarClient(h.source_http(SourceName.S2), **kwargs)


# --- 400 detection robustness -----------------------------------------------------------


async def test_400_with_extra_suffix_text_is_matched() -> None:
    """Robustness (should pass): the substring match catches decorated messages."""
    h = Harness()
    s2 = make_s2(h)
    with mocked_sources(
        [],
        extra={key_for("POST", BATCH_URL): no_valid_ids("No valid paper ids given (batch of 1)")},
    ):
        assert await s2.get_papers([UNKNOWN_DOI]) == [None]
    await h.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": {"nested": "no valid paper ids given"}}),
        httpx.Response(400, json={"error": ["No valid paper ids given"]}),
        httpx.Response(400, json={"err": "No valid paper ids given"}),
        httpx.Response(
            400, content=b"No valid paper ids given", headers={"content-type": "text/plain"}
        ),
        httpx.Response(400, json={"error": "no valid paper id given"}),  # different wording
    ],
    ids=["error-dict", "error-list", "wrong-field", "plain-text", "different-wording"],
)
async def test_non_matching_400_bodies_stay_permanent_errors(response: httpx.Response) -> None:
    """Only a string ``error`` field containing the phrase (case-insensitively) counts."""
    h = Harness()
    s2 = make_s2(h)
    with (
        mocked_sources([], extra={key_for("POST", BATCH_URL): response}),
        pytest.raises(SourceError, match="HTTP 400"),
    ):
        await s2.get_papers([UNKNOWN_DOI])
    await h.aclose()


async def test_mixed_batch_null_entry_caches_only_the_unknown_id() -> None:
    """A mixed batch (200 with a null entry) must negative-cache only the unknown id; the known
    id gets a positive entry and is served from cache afterwards."""
    h = Harness()
    s2 = make_s2(h, cache=True)
    mixed = httpx.Response(
        200,
        json=[
            None,
            {
                "paperId": "0" * 40,
                "title": "Known",
                "externalIds": {"DOI": KNOWN_DOI.value},
                "references": [],
            },
        ],
    )
    with mocked_sources([], extra={key_for("POST", BATCH_URL): mixed}):
        results = await s2.get_papers([UNKNOWN_DOI, KNOWN_DOI])
    assert results[0] is None and results[1] is not None
    seen: list[httpx.Request] = []
    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): mixed}):
        again = await s2.get_papers([UNKNOWN_DOI, KNOWN_DOI])
    assert again[0] is None and again[1] is not None
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []  # both cached
    await h.aclose()


async def test_negative_cache_entry_is_upgraded_by_a_later_positive_result() -> None:
    """Self-heal check: an id negative-cached from an all-unknown 400 is upgraded to a positive
    entry when a later batch (mixed) returns a paper for it — no permanent poisoning."""
    h = Harness()
    s2 = make_s2(h, cache=True)
    with mocked_sources([], extra={key_for("POST", BATCH_URL): no_valid_ids()}):
        assert await s2.get_papers([UNKNOWN_DOI]) == [None]
    mixed = httpx.Response(
        200,
        json=[
            {
                "paperId": "0" * 40,
                "title": "Now known",
                "externalIds": {"DOI": UNKNOWN_DOI.value},
                "references": [],
            }
        ],
    )
    with mocked_sources([], extra={key_for("POST", BATCH_URL): mixed}):
        results = await s2.get_papers([UNKNOWN_DOI])
    assert results[0] is not None and results[0].title == "Now known"
    seen: list[httpx.Request] = []
    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): mixed}):
        again = await s2.get_papers([UNKNOWN_DOI])
    assert again[0] is not None
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []
    await h.aclose()


async def test_400_negative_caches_every_id_in_chunk_including_wellformed_ones() -> None:
    """CHARACTERIZATION (review finding candidate): the 400 is trusted to mean "every id in the
    batch is unknown", and every id in the chunk is negative-cached — including well-formed ids
    that S2 may never have evaluated individually (e.g. when the batch also contained a
    malformed id that itself triggered the 400). If the live API can return this 400 for a
    batch that contains a *known* id (e.g. triggered by a malformed sibling id), the known id
    is poisoned for the whole cache TTL (negative entries are cache hits, never re-fetched).

    Review expectation: only ids that are well-formed per S2's id grammar should be
    negative-cached from a 400 (or the 400 should trigger per-id GETs to confirm).
    """
    h = Harness()
    s2 = make_s2(h, cache=True)
    malformed = Identifier(kind=IdKind.S2, value="not-a-real-s2-id")
    with mocked_sources([], extra={key_for("POST", BATCH_URL): no_valid_ids()}):
        results = await s2.get_papers([malformed, KNOWN_DOI])
    assert results == [None, None]
    # KNOWN_DOI is now negative-cached even though a live mixed batch would have returned it:
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("POST", BATCH_URL): paper_response(KNOWN_DOI.value)},
    ):
        again = await s2.get_papers([KNOWN_DOI])
    assert again[0] is not None, "known id was poisoned by the 400 negative cache"
    await h.aclose()


# --- fragment stripping -----------------------------------------------------------------


async def test_landing_fetch_strips_fragment_with_id_like_text(settings: Settings) -> None:
    """The landing-page GET must not carry the fragment — even when the fragment contains
    id-like text (``#!/doi/10.9999/x``)."""
    url = "https://www.cureus.com/articles/32620-my-article-title#!/doi/10.9999/fragment-id"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(403, content=b"Forbidden")

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(side_effect=handler)
        result = await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert result.refused is True and result.fetch_status == 403
    assert seen and all("#" not in str(r.url) for r in seen), [str(r.url) for r in seen]


def test_slug_phrase_ignores_id_in_fragment() -> None:
    url = "https://www.cureus.com/articles/32620-my-article-title#!/10.9999/fragment-id"
    assert slug_title_phrase(url) == "my article title"


def test_parse_identifier_known_host_url_with_fragment() -> None:
    parsed = parse_identifier("https://doi.org/10.7759/cureus.32620#!/")
    assert isinstance(parsed, Identifier)
    assert parsed.kind is IdKind.DOI and parsed.value == "10.7759/cureus.32620"


def test_parse_identifier_bare_doi_with_fragment() -> None:
    """CHARACTERIZATION: a bare pasted DOI followed by a URL fragment (anchor copied along,
    e.g. "10.7759/cureus.32620#ref-1") — the fragment must not end up inside the DOI value."""
    parsed = parse_identifier("10.7759/cureus.32620#ref-1")
    assert isinstance(parsed, Identifier)
    assert parsed.kind is IdKind.DOI
    assert parsed.value == "10.7759/cureus.32620", (
        f"DOI value polluted by fragment: {parsed.value!r}"
    )
