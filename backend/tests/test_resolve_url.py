"""Tests for ``paperz.pipeline.resolve_url`` (T4b): resolving a publisher landing page to an
identifier via its ``citation_*`` / ``dc.identifier`` meta tags.

The HTML pages are hand-made fixtures under ``backend/tests/pages/`` (kept out of
``tests/fixtures/`` because ``fixture_support.build_fixture_index`` maps every directory there
to a ``SourceName``). All HTTP goes through respx — no live network.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from respx.router import MockRouter

from paperz.contracts.sources import Identifier, IdKind, UnresolvedUrl
from paperz.core.settings import Settings
from paperz.pipeline.resolve_url import (
    extract_meta_identifier,
    is_fetchable_url,
    resolve_unresolved_url,
)

PAGES_DIR = Path(__file__).parent / "pages"


def page(name: str) -> bytes:
    return (PAGES_DIR / name).read_bytes()


def html(
    body: bytes, status: int = 200, content_type: str = "text/html; charset=utf-8"
) -> httpx.Response:
    return httpx.Response(status, content=body, headers={"content-type": content_type})


@contextmanager
def mocked_pages(mapping: dict[str, httpx.Response | BaseException]) -> Iterator[MockRouter]:
    """Serve ``mapping`` (exact URL -> response or exception) through respx; unknown -> 404."""
    with MockRouter(assert_all_called=False) as router:

        def handler(request: httpx.Request) -> httpx.Response:
            entry = mapping.get(str(request.url))
            if entry is None:
                return httpx.Response(404, json={"error": f"no fixture for {request.url}"})
            if isinstance(entry, BaseException):
                raise entry
            return entry

        router.route().mock(side_effect=handler)
        yield router


# ------------------------------------------------------------- pure meta-tag parsing


def test_extract_doi_meta() -> None:
    assert extract_meta_identifier(page("publisher_doi.html")) == Identifier(
        kind=IdKind.DOI, value="10.1038/s41586-017-0001-x"
    )


def test_extract_arxiv_meta() -> None:
    assert extract_meta_identifier(page("arxiv_meta.html")) == Identifier(
        kind=IdKind.ARXIV, value="1706.03762"
    )


def test_extract_pmid_meta() -> None:
    assert extract_meta_identifier(page("pmid_meta.html")) == Identifier(
        kind=IdKind.PMID, value="29876543"
    )


def test_extract_dc_identifier_normalizes_url_and_version() -> None:
    # dc.identifier is "https://doi.org/10.1101/2020.05.01.123456v3": the bioRxiv DOI keeps no
    # version suffix (contracts.sources.Identifier normalization rules).
    assert extract_meta_identifier(page("dc_identifier.html")) == Identifier(
        kind=IdKind.DOI, value="10.1101/2020.05.01.123456"
    )


def test_first_citation_doi_wins() -> None:
    assert extract_meta_identifier(page("multiple_doi.html")) == Identifier(
        kind=IdKind.DOI, value="10.1000/first-doi"
    )


def test_meta_name_is_case_insensitive() -> None:
    assert extract_meta_identifier(page("uppercase_meta.html")) == Identifier(
        kind=IdKind.DOI, value="10.1109/jproc.2020.1234567"
    )


def test_unparseable_tag_is_skipped() -> None:
    assert extract_meta_identifier(page("bad_then_good.html")) == Identifier(
        kind=IdKind.ARXIV, value="2101.00001"
    )


def test_no_meta_returns_none() -> None:
    assert extract_meta_identifier(page("no_meta.html")) is None
    assert extract_meta_identifier(b"") is None
    assert extract_meta_identifier(b"not html at all <<<") is None


# ------------------------------------------------------------- fetch + resolve


async def test_resolve_doi_page(settings: Settings) -> None:
    url = "https://www.nature.com/articles/s41586-017-0001-x"
    with mocked_pages({url: html(page("publisher_doi.html"))}):
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result == Identifier(kind=IdKind.DOI, value="10.1038/s41586-017-0001-x")


async def test_resolve_arxiv_only_page(settings: Settings) -> None:
    url = "https://example.org/journal/article/42"
    with mocked_pages({url: html(page("arxiv_meta.html"))}):
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result == Identifier(kind=IdKind.ARXIV, value="1706.03762")


async def test_resolve_follows_redirect(settings: Settings) -> None:
    old = "https://publisher.example/old-article"
    new = "https://publisher.example/articles/10.1101/2020.05.01.123456"
    with mocked_pages(
        {
            old: httpx.Response(301, headers={"location": new}),
            new: html(page("dc_identifier.html")),
        }
    ):
        result = await resolve_unresolved_url(UnresolvedUrl(url=old), settings=settings)
    assert result == Identifier(kind=IdKind.DOI, value="10.1101/2020.05.01.123456")


async def test_resolve_404_returns_none(settings: Settings) -> None:
    url = "https://publisher.example/missing"
    with mocked_pages({url: html(b"gone", status=404)}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_non_html_returns_none(settings: Settings) -> None:
    url = "https://publisher.example/paper.pdf"
    with mocked_pages({url: html(b"%PDF-1.7 ...", content_type="application/pdf")}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_network_error_returns_none(settings: Settings) -> None:
    url = "https://down.example/article"
    with mocked_pages({url: httpx.ConnectError("connection refused")}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_page_without_meta_returns_none(settings: Settings) -> None:
    url = "https://publisher.example/no-meta"
    with mocked_pages({url: html(page("no_meta.html"))}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_respects_size_bound(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperz.pipeline.resolve_url as resolve_url

    url = "https://publisher.example/huge"
    big = page("publisher_doi.html") + b"<div>" + b"x" * (5 * 1024 * 1024)
    monkeypatch.setattr(resolve_url, "MAX_PAGE_BYTES", 4096)
    with mocked_pages({url: html(big)}):
        # The page is cut off after 4096 bytes, but the meta tags are in <head>, so the DOI is
        # still found.
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result == Identifier(kind=IdKind.DOI, value="10.1038/s41586-017-0001-x")


# ------------------------------------------------------------- SSRF guard


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000/api/v1/health",
        "https://localhost/admin",
        "http://sub.localhost/x",
        "http://127.0.0.1:5432/",
        "http://127.1/",
        "http://10.0.0.5/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://0.0.0.0/",
        "file:///etc/passwd",
        "ftp://example.com/x",
        "gopher://127.0.0.1:6379/_INFO",
        "http://2130706433/",  # integer form of 127.0.0.1
        "not a url",
        "",
    ],
)
def test_is_fetchable_url_rejects_private_and_non_http(url: str) -> None:
    assert is_fetchable_url(url) is False


@pytest.mark.parametrize(
    "url",
    [
        "https://publisher.example/article/1",
        "http://example.com/",
        "https://arxiv.org/abs/2101.00001",
        "http://8.8.8.8/",  # a public IP literal is allowed
    ],
)
def test_is_fetchable_url_allows_public_urls(url: str) -> None:
    assert is_fetchable_url(url) is True


async def test_resolve_refuses_private_url_without_fetching(settings: Settings) -> None:
    url = "http://169.254.169.254/latest/meta-data"
    with mocked_pages({}) as router:  # any request would 404; none must even be made
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result is None
    assert router.calls.call_count == 0
