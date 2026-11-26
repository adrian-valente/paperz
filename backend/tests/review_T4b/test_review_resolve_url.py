"""Adversarial review tests (T4b): resolve_unresolved_url / extract_meta_identifier edge cases.

All HTTP goes through respx — no live network. These are mostly regression (passing) tests
pinning down the documented behaviour of the meta-tag resolution.
"""

from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest
from respx.router import MockRouter

from paperz.contracts.sources import Identifier, IdKind, UnresolvedUrl
from paperz.core.settings import Settings
from paperz.pipeline.resolve_url import extract_meta_identifier, resolve_unresolved_url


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


def html(
    body: str, status: int = 200, content_type: str = "text/html; charset=utf-8"
) -> httpx.Response:
    return httpx.Response(status, content=body.encode(), headers={"content-type": content_type})


# ------------------------------------------------------------- pure parsing (passing)


def test_citation_doi_with_full_url_content() -> None:
    page = (
        '<html><head><meta name="citation_doi" content="https://doi.org/10.1234/ABC"></head></html>'
    )
    assert extract_meta_identifier(page) == Identifier(kind=IdKind.DOI, value="10.1234/abc")


def test_dc_identifier_with_arxiv_url() -> None:
    page = '<html><head><meta name="dc.identifier" content="https://arxiv.org/abs/2101.00001v2"></head></html>'
    assert extract_meta_identifier(page) == Identifier(kind=IdKind.ARXIV, value="2101.00001")


def test_citation_pmid_with_prefix() -> None:
    page = '<html><head><meta name="citation_pmid" content="PMID: 12345678"></head></html>'
    assert extract_meta_identifier(page) == Identifier(kind=IdKind.PMID, value="12345678")


def test_citation_doi_beats_citation_arxiv_id() -> None:
    page = (
        "<html><head>"
        '<meta name="citation_arxiv_id" content="1706.03762">'
        '<meta name="citation_doi" content="10.1038/x">'
        "</head></html>"
    )
    assert extract_meta_identifier(page) == Identifier(kind=IdKind.DOI, value="10.1038/x")


def test_malicious_html_does_not_crash_or_leak() -> None:
    # Script/style content and entity tricks must not crash the parser nor produce a value.
    page = (
        "<html><head><script>alert('x')</script>"
        "<meta name='citation_doi' content='10.1234/ok'>"
        "</head><body>&lt;meta name='citation_doi' content='10.1234/fake'&gt;</body></html>"
    )
    assert extract_meta_identifier(page) == Identifier(kind=IdKind.DOI, value="10.1234/ok")
    assert extract_meta_identifier("<html><body><script>" + "alert(1);" * 10000) is None


def test_empty_and_binary_input() -> None:
    assert extract_meta_identifier(b"") is None
    assert extract_meta_identifier(b"\x00\x01\x02\xff\xfe") is None


# ------------------------------------------------------------- fetch + resolve (passing)


async def test_resolve_page_without_content_type_header(settings: Settings) -> None:
    url = "https://publisher.example/no-ct"
    body = '<html><head><meta name="citation_doi" content="10.5555/xyz"></head></html>'
    response = httpx.Response(200, content=body.encode())  # no content-type header at all
    with mocked_pages({url: response}):
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result == Identifier(kind=IdKind.DOI, value="10.5555/xyz")


async def test_resolve_rejects_text_plain_serving_html(settings: Settings) -> None:
    url = "https://publisher.example/plain"
    with mocked_pages(
        {url: html("<meta name='citation_doi' content='10.1/a'>", content_type="text/plain")}
    ):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None


async def test_resolve_truncates_huge_page_but_reads_meta(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperz.pipeline.resolve_url as resolve_url

    url = "https://publisher.example/huge"
    head = "<html><head><meta name='citation_doi' content='10.7777/huge'></head><body>"
    big = head + "x" * (8 * 1024 * 1024)
    monkeypatch.setattr(resolve_url, "MAX_PAGE_BYTES", 1024)
    with mocked_pages({url: html(big)}):
        result = await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings)
    assert result == Identifier(kind=IdKind.DOI, value="10.7777/huge")


async def test_resolve_timeout_returns_none(settings: Settings) -> None:
    url = "https://slow.example/article"
    with mocked_pages({url: httpx.ReadTimeout("too slow")}):
        assert await resolve_unresolved_url(UnresolvedUrl(url=url), settings=settings) is None
