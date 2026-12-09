"""Tests for landing-page *outages* raise :class:`SourceUnavailable` (so the resolve step's
runner defers the queue item instead of failing the paper), while *refusals* (403 etc.) keep
permanent-failure behaviour. All HTTP goes through respx — no live network.

The pinned contract of the best-effort helper :func:`resolve_unresolved_url` (``None`` when the
page cannot be fetched — see ``review_upsert_merge``) is preserved: it swallows the outage error,
while the step-facing :func:`resolve_landing_page` raises it.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest
from respx.router import MockRouter

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    Identifier,
    IdKind,
    SourcePaper,
    SourceUnavailable,
    UnresolvedUrl,
)
from paperz.core.settings import Settings
from paperz.pipeline.resolve_url import (
    OUTAGE_RETRY_AFTER_S,
    resolve_landing_page,
    resolve_unresolved_url,
)

PAGE = b'<html><head><meta name="citation_doi" content="10.1234/abc"></head><body>x</body></html>'


@contextmanager
def mocked_pages(mapping: dict[str, httpx.Response | BaseException]) -> Iterator[MockRouter]:
    with MockRouter(assert_all_called=False) as router:

        def handler(request: httpx.Request) -> httpx.Response:
            entry = mapping.get(str(request.url))
            if entry is None:
                return httpx.Response(404, json={"error": "no fixture"})
            if isinstance(entry, BaseException):
                raise entry
            return entry

        router.route().mock(side_effect=handler)
        yield router


def html(body: bytes, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=body, headers={"content-type": "text/html"})


class _BreakerOpenSearcher:
    """A Crossref stand-in whose circuit breaker is open."""

    async def search_bibliographic(self, query: str, *, rows: int = 5) -> list[SourcePaper]:
        raise SourceUnavailable(SourceName.CROSSREF, 60.0, "breaker open")


# --- outages raise on the step-facing path ---------------------------------------------


async def test_landing_page_503_raises_source_unavailable(settings: Settings) -> None:
    url = "https://publisher.example/article"
    with (
        mocked_pages({url: html(b"oops", status=503)}),
        pytest.raises(SourceUnavailable) as exc_info,
    ):
        await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert exc_info.value.retry_after_s == OUTAGE_RETRY_AFTER_S
    assert "publisher.example" in str(exc_info.value)


async def test_landing_page_timeout_raises_source_unavailable(settings: Settings) -> None:
    url = "https://slow.example/article"
    with (
        mocked_pages({url: httpx.ReadTimeout("too slow")}),
        pytest.raises(SourceUnavailable),
    ):
        await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)


async def test_landing_page_connection_error_raises_source_unavailable(settings: Settings) -> None:
    url = "https://down.example/article"
    with (
        mocked_pages({url: httpx.ConnectError("connection refused")}),
        pytest.raises(SourceUnavailable),
    ):
        await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)


async def test_searcher_breaker_open_propagates_as_source_unavailable(settings: Settings) -> None:
    """The Crossref fallback's own outage (breaker open) propagates: defer, don't fail."""
    # The slug must carry >= 3 words for the title fallback to run at all.
    url = "https://publisher.example/some-long-article-title-here"
    with (
        mocked_pages({url: html(b"<html><head></head><body>no meta</body></html>")}),
        pytest.raises(SourceUnavailable) as exc_info,
    ):
        await resolve_landing_page(
            UnresolvedUrl(url=url), settings=settings, searcher=_BreakerOpenSearcher()
        )
    assert exc_info.value.source == SourceName.CROSSREF


# --- refusals and definitive answers keep their behaviour ------------------------------


async def test_landing_page_403_is_still_a_refusal_not_an_outage(settings: Settings) -> None:
    url = "https://www.cureus.com/articles/32620-x"
    with mocked_pages({url: html(b"Forbidden", status=403)}):
        result = await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert result.refused is True
    assert result.fetch_status == 403
    assert result.identifier is None


async def test_landing_page_404_is_not_an_outage(settings: Settings) -> None:
    url = "https://publisher.example/missing"
    with mocked_pages({url: html(b"gone", status=404)}):
        result = await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert result.refused is False
    assert result.fetch_status == 404


async def test_landing_page_200_with_meta_still_resolves(settings: Settings) -> None:
    url = "https://publisher.example/article"
    with mocked_pages({url: html(PAGE)}):
        result = await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert result.identifier == Identifier(kind=IdKind.DOI, value="10.1234/abc")


# --- the best-effort helper keeps returning None on outages (pinned contract) -----------


async def test_resolve_unresolved_url_returns_none_on_outage(settings: Settings) -> None:
    url = "https://down.example/article"
    with mocked_pages({url: html(b"oops", status=502)}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None
    with mocked_pages({url: httpx.ReadTimeout("too slow")}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_unresolved_url_still_resolves_and_refuses(settings: Settings) -> None:
    url = "https://publisher.example/article"
    with mocked_pages({url: html(PAGE)}):
        assert await resolve_unresolved_url(
            UnresolvedUrl(url=url), settings=settings
        ) == Identifier(kind=IdKind.DOI, value="10.1234/abc")
    with mocked_pages({url: html(b"Forbidden", status=403)}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None
