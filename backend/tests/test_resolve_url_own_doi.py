"""Tests for the page's own DOI (BibTeX / JSON-LD) and the page-metadata extraction in
``paperz.pipeline.resolve_url`` (the papers no catalogue knows).

The HTML pages are hand-made fixtures under ``backend/tests/pages/``. Pure functions, no
network.
"""

from datetime import date
from pathlib import Path

from paperz.contracts.sources import Identifier, IdKind, UnresolvedUrl
from paperz.core.settings import Settings
from paperz.pipeline.resolve_url import (
    extract_page_metadata,
    page_own_doi,
    resolve_landing_page,
    titles_match,
)

PAGES_DIR = Path(__file__).parent / "pages"

ALPHAXIV_URL = "https://www.alphaxiv.example.org/abs/2611.mistral-large-4"


def page(name: str) -> bytes:
    return (PAGES_DIR / name).read_bytes()


# ------------------------------------------------------------- page metadata


def test_extract_page_metadata_reads_the_citation_tags() -> None:
    meta = extract_page_metadata(page("alphaxiv_like.html"))
    assert meta.title == "A Study of Synthetic Reasoning in Large Models"
    assert meta.authors == ("Ada Venn", "Grace Hopper", "Alan Turing")
    assert meta.publication_date == date(2026, 11, 3)
    assert meta.venue == "Transactions on Synthetic Intelligence"
    # description / og:description are long enough here, so the abstract is taken.
    assert meta.abstract is not None and meta.abstract.startswith("We study synthetic reasoning")
    assert meta.pdf_url == "https://www.alphaxiv.example.org/pdf/2611.mistral-large-4.pdf"


def test_extract_page_metadata_date_forms() -> None:
    escaped = extract_page_metadata(page("escaped_js_bibtex.html"))
    assert escaped.publication_date == date(2026, 11, 4)
    assert extract_page_metadata(page("jsonld_doi.html")).publication_date == date(2026, 1, 1)


def test_extract_page_metadata_title_and_abstract_fallbacks() -> None:
    meta = extract_page_metadata(page("escaped_js_bibtex.html"))
    # og:title is the title fallback; citation_publisher the venue fallback.
    assert meta.title == "Escaped & JS BibTeX Page"
    assert meta.venue == "Example Publisher"
    # citation_abstract is trusted even when shorter than 200 characters.
    assert meta.abstract is not None and meta.abstract.startswith("A short abstract tag")


def test_extract_page_metadata_short_description_is_not_an_abstract() -> None:
    meta = extract_page_metadata(page("no_meta.html"))
    assert meta.title is None
    assert meta.authors == ()
    assert meta.abstract is None  # the description is far below MIN_ABSTRACT_CHARS
    assert meta.pdf_url is None


def test_extract_page_metadata_empty_page() -> None:
    meta = extract_page_metadata(b"")
    assert meta.title is None and meta.authors == () and meta.abstract is None


# ------------------------------------------------------------- the page's own DOI


def test_own_doi_from_bibtex_block_matching_the_landing_url() -> None:
    assert (
        page_own_doi(page("alphaxiv_like.html"), landing_url=ALPHAXIV_URL, page_title=None)
        == "10.83249/5c31-7598"
    )


def test_own_doi_ignores_reference_dois_elsewhere_on_the_page() -> None:
    # A bare DOI in the body text (a reference) is never taken: only BibTeX/JSON-LD entries
    # belonging to the page count.
    html = (
        page("bibtex_other_paper.html").replace(b"doi = {10.83249/other-777},", b"")
        + b"<p>Cites 10.83249/other-777 in the text.</p>"
    )
    assert (
        page_own_doi(
            html,
            landing_url="https://www.example.org/abs/this-page",
            page_title="This Page Is About Something Else Entirely",
        )
        is None
    )


def test_own_doi_from_bibtex_title_match_when_url_differs() -> None:
    assert (
        page_own_doi(
            page("bibtex_title_match.html"),
            landing_url="https://www.example.org/abs/this-page",
            page_title="Title Match via the BibTeX Entry",
        )
        == "10.83249/title-333"
    )


def test_own_doi_rejects_a_bibtex_entry_of_another_paper() -> None:
    assert (
        page_own_doi(
            page("bibtex_other_paper.html"),
            landing_url="https://www.example.org/abs/this-page",
            page_title="This Page Is About Something Else Entirely",
        )
        is None
    )


def test_own_doi_from_html_escaped_js_string_bibtex() -> None:
    assert (
        page_own_doi(
            page("escaped_js_bibtex.html"),
            landing_url="https://www.example.org/abs/escaped-js-bibtex",
            page_title="Escaped & JS BibTeX Page",
        )
        == "10.83249/escaped-1"
    )


def test_own_doi_from_jsonld() -> None:
    assert (
        page_own_doi(
            page("jsonld_doi.html"),
            landing_url="https://www.example.org/articles/jsonld-doi-page",
            page_title="A JSON-LD Described Article",
        )
        == "10.83249/jsonld-42"
    )


def test_own_doi_jsonld_of_another_article_is_rejected() -> None:
    html = page("jsonld_doi.html").replace(
        b'"name": "A JSON-LD Described Article"', b'"name": "Some Other Article"'
    )
    assert (
        page_own_doi(
            html,
            landing_url="https://www.example.org/articles/jsonld-doi-page",
            page_title="A JSON-LD Described Article",
        )
        is None
    )


def test_own_doi_no_bibtex_no_jsonld() -> None:
    assert (
        page_own_doi(
            page("no_meta.html"),
            landing_url="https://publisher.example/articles/no-meta",
            page_title=None,
        )
        is None
    )


def test_own_doi_url_match_ignores_scheme_www_and_trailing_slash() -> None:
    html = page("alphaxiv_like.html")
    for landing in (
        "https://www.alphaxiv.example.org/abs/2611.mistral-large-4",
        "http://alphaxiv.example.org/abs/2611.mistral-large-4/",
        "https://www.alphaxiv.example.org/abs/2611.mistral-large-4#abstract",
    ):
        assert page_own_doi(html, landing_url=landing, page_title=None) == "10.83249/5c31-7598"


# ------------------------------------------------------------- titles_match


def test_titles_match_token_rule() -> None:
    assert titles_match("A Study of Synthetic Reasoning", "a study of synthetic reasoning!")
    assert not titles_match("A Study of Synthetic Reasoning", "A Completely Different Paper")
    assert not titles_match("Short", "A Much Longer Title About Something Else Entirely")
    assert not titles_match(None, "x") and not titles_match("x", None)


# ------------------------------------------- resolve_landing_page keeps the metadata


async def test_resolve_landing_page_keeps_page_metadata_and_own_doi(settings: Settings) -> None:
    import httpx
    import respx

    with respx.mock(assert_all_called=False) as router:
        router.get(ALPHAXIV_URL).mock(
            return_value=httpx.Response(
                200,
                content=page("alphaxiv_like.html"),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        )
        resolution = await resolve_landing_page(UnresolvedUrl(url=ALPHAXIV_URL), settings=settings)
    assert resolution.identifier == Identifier(kind=IdKind.DOI, value="10.83249/5c31-7598")
    assert resolution.page_metadata is not None
    assert resolution.page_metadata.title == "A Study of Synthetic Reasoning in Large Models"
    assert resolution.page_metadata.authors == ("Ada Venn", "Grace Hopper", "Alan Turing")
    assert resolution.page_metadata.pdf_url is not None
    assert resolution.refused is False


async def test_resolve_landing_page_without_identifier_keeps_page_metadata(
    settings: Settings,
) -> None:
    import httpx
    import respx

    url = "https://www.alphaxiv.example.org/abs/no-doi-anywhere"
    with respx.mock(assert_all_called=False) as router:
        router.get(url).mock(
            return_value=httpx.Response(
                200,
                content=page("alphaxiv_like.html").replace(b"doi = {10.83249/5c31-7598},", b""),
                headers={"content-type": "text/html; charset=utf-8"},
            )
        )
        resolution = await resolve_landing_page(UnresolvedUrl(url=url), settings=settings)
    assert resolution.identifier is None
    assert resolution.page_metadata is not None
    assert resolution.page_metadata.title is not None
