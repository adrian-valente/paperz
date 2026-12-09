"""resolving publisher URLs to identifiers *without fetching the page*.

Publishers behind bot protection (Cloudflare et al.) answer automated fetches with ``403`` +
``cf-mitigated: challenge``, but the pasted URL itself often identifies the paper. These tests
cover the URL-derived identifier rules in ``paperz.pipeline.resolve_url`` — a DOI embedded in
the URL path or a ``doi=`` query parameter (:func:`doi_from_url`), a
``nature.com/articles/<id>`` URL (:func:`nature_article_doi`), and an Elsevier PII resolved
through Crossref's ``alternative-id`` filter (:func:`elsevier_pii_from_url` +
:class:`AlternativeIdSearcher`) — and their wiring into :func:`resolve_landing_page` and the
``resolve`` step: when the URL yields an identifier, the page is never fetched.

All page HTTP goes through respx (no live network); the Crossref lookups use fakes.
"""

from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourcePaper,
    SourceUnavailable,
    UnresolvedUrl,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.resolve_url import (
    PII_LOOKUP_ROWS,
    doi_from_url,
    elsevier_pii_from_url,
    nature_article_doi,
    normalize_pii,
    resolve_landing_page,
)
from paperz.pipeline.steps.resolve import ResolveStep
from tests.test_resolve_landing_pages import (
    CUREUS_SLUG,
    CUREUS_URL,
    CUREUS_URL_NO_FRAGMENT,
    FakeSearcher,
    html,
    make_ctx,
    mocked_pages,
)

# The live URLs from the task (2026-11-30): all of them sat behind bot protection or served
# pages without a citation_doi meta tag to bots.
ACM_URL = "https://dl.acm.org/doi/10.1145/3442188.3445922"
ACM_DOI = "10.1145/3442188.3445922"
ANNUAL_REVIEWS_URL = "https://www.annualreviews.org/content/journals/10.1146/annurev.neuro.24.1.167"
ANNUAL_REVIEWS_DOI = "10.1146/annurev.neuro.24.1.167"
CELL_URL = "https://www.cell.com/neuron/fulltext/S0896-6273(18)30543-9"
CELL_PII = "S0896627318305439"
CELL_DOI = "10.1016/j.neuron.2018.07.003"
SD_OLD_PII_URL = "https://www.sciencedirect.com/science/article/abs/pii/0893608089900208?via%3Dihub"
SD_OLD_PII = "0893608089900208"
SD_OLD_PII_DOI = "10.1016/0893-6080(89)90020-8"
SD_PII_URL = "https://www.sciencedirect.com/science/article/abs/pii/S0959438817300429"
SD_PII = "S0959438817300429"
SD_PII_DOI = "10.1016/j.conb.2017.06.003"
NATURE_URL = "https://www.nature.com/articles/nature12160"
NATURE_DOI = "10.1038/nature12160"


class FakeAlternativeIdSearcher:
    """A Crossref stand-in with ``lookup_by_alternative_id`` (U1 PII lookups): records the
    (alternative_id, rows) calls, returns canned hits or raises a canned error."""

    def __init__(
        self,
        hits: list[SourcePaper] | None = None,
        error: Exception | None = None,
    ) -> None:
        self._hits = list(hits or [])
        self._error = error
        self.calls: list[tuple[str, int]] = []

    async def lookup_by_alternative_id(
        self, alternative_id: str, *, rows: int = PII_LOOKUP_ROWS
    ) -> list[SourcePaper]:
        self.calls.append((alternative_id, rows))
        if self._error is not None:
            raise self._error
        return list(self._hits)


class FakeCrossref(FakeSearcher):
    """``FakeSearcher`` (bibliographic search + get_paper records) plus the U1
    ``lookup_by_alternative_id``, so the resolve step sees a Crossref-shaped client."""

    def __init__(self, hits: list[SourcePaper] | None = None) -> None:
        super().__init__(hits)
        self.pii_calls: list[tuple[str, int]] = []
        self._pii_hits: list[SourcePaper] = []

    def add_pii_hit(self, paper: SourcePaper) -> None:
        self._pii_hits.append(paper)

    async def lookup_by_alternative_id(
        self, alternative_id: str, *, rows: int = PII_LOOKUP_ROWS
    ) -> list[SourcePaper]:
        self.pii_calls.append((alternative_id, rows))
        return list(self._pii_hits)


def pii_hit(doi: str, **overrides: Any) -> SourcePaper:
    fields: dict[str, Any] = {
        "source": SourceName.CROSSREF,
        "ids": ExternalIds(doi=doi),
        "title": "The article behind a PII",
    }
    fields.update(overrides)
    return SourcePaper(**fields)


# ------------------------------------------------------------- pure: DOI in the URL


@pytest.mark.parametrize(
    "url,expected",
    [
        (ACM_URL, ACM_DOI),
        # a query string after the DOI changes nothing (urlsplit separates it)
        (ACM_URL + "?foo=bar&baz=1", ACM_DOI),
        # publisher-view trailing segments are stripped, not treated as DOI suffix
        ("https://dl.acm.org/doi/10.1145/3442188.3445922/full", ACM_DOI),
        ("https://dl.acm.org/doi/10.1145/3442188.3445922/abstract", ACM_DOI),
        ("https://dl.acm.org/doi/10.1145/3442188.3445922/pdf", ACM_DOI),
        ("https://dl.acm.org/doi/10.1145/3442188.3445922/suppl_file", ACM_DOI),
        ("https://dl.acm.org/doi/full/10.1145/3442188.3445922", ACM_DOI),
        ("https://dl.acm.org/doi/abs/10.1145/3442188.3445922", ACM_DOI),
        ("https://dl.acm.org/doi/epdf/10.1145/3442188.3445922", ACM_DOI),
        ("https://dl.acm.org/doi/10.1145/3442188.3445922.pdf", ACM_DOI),
        (ANNUAL_REVIEWS_URL, ANNUAL_REVIEWS_DOI),
        # the DOI is searched anywhere in the path, after any of the common prefixes
        ("https://example.com/article/10.1234/some-suffix", "10.1234/some-suffix"),
        ("https://example.com/content/journals/10.1234/x", "10.1234/x"),
        # percent-encoded slash inside the DOI, and an encoded suffix
        ("https://example.com/doi/10.1234%2Fabc-def", "10.1234/abc-def"),
        ("https://example.com/doi/10.1234/abc%2Fdef", "10.1234/abc/def"),
        # a doi= query parameter (bare, percent-encoded, or a full doi.org URL)
        ("https://example.com/x?doi=10.1145/3442188.3445922", ACM_DOI),
        ("https://example.com/x?doi=10.1145%2F3442188.3445922", ACM_DOI),
        ("https://example.com/x?doi=https%3A%2F%2Fdoi.org%2F10.1145%2F3442188.3445922", ACM_DOI),
        ("https://example.com/x?DOI=10.1145/3442188.3445922", ACM_DOI),  # key case-insensitive
        # fragment and case: normalized like a pasted DOI (lowercased)
        ("https://example.com/doi/10.1145/ABC-DEF#page=2", "10.1145/abc-def"),
    ],
)
def test_doi_from_url_accepts(url: str, expected: str) -> None:
    assert doi_from_url(url) == Identifier(kind=IdKind.DOI, value=expected)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/articles/12-my-title-here",  # no DOI-shaped match
        "https://example.com/abs/2101.00001",  # arXiv-like path, not a DOI
        "https://example.com/pdf/2101.00001v2",  # arXiv pdf path, not a DOI
        "https://example.com/10.1234",  # registrant but no suffix
        "https://example.com/10.12/x",  # registrant too short for a URL-embedded DOI
        "https://example.com/doi/10.1145",  # no slash after the registrant
        "https://www.cell.com/neuron/fulltext/S0896-6273(18)30543-9",  # a PII, not a DOI
        "https://www.nature.com/articles/nature12160",  # nature id, not a DOI in the path
        "https://example.com/",  # nothing
        "not a url",
    ],
)
def test_doi_from_url_rejects(url: str) -> None:
    assert doi_from_url(url) is None


# ------------------------------------------------------------- pure: nature.com


@pytest.mark.parametrize(
    "url,expected",
    [
        (NATURE_URL, NATURE_DOI),
        ("https://nature.com/articles/s41586-020-2649-2", "10.1038/s41586-020-2649-2"),
        ("https://www.nature.com/articles/nn.4244", "10.1038/nn.4244"),
        ("https://www.nature.com/articles/ncomms1234", "10.1038/ncomms1234"),
        ("https://www.nature.com/articles/nature12160/", NATURE_DOI),  # trailing slash
        ("https://www.nature.com/articles/NATURE12160", NATURE_DOI),  # case normalized
    ],
)
def test_nature_article_doi_accepts(url: str, expected: str) -> None:
    assert nature_article_doi(url) == Identifier(kind=IdKind.DOI, value=expected)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.nature.com/articles/nature12160/full",  # view path, not the article path
        "https://www.nature.com/articles/nature12160/metrics",
        "https://www.nature.com/",  # no article
        "https://www.nature.com/subjects/neuroscience",
        "https://www.nature.com/articles/sitemap.xml",  # a file, not an article id
        "https://example.com/articles/nature12160",  # not nature.com
        "https://www.nature.com.evil.com/articles/nature12160",  # lookalike host
        "https://notnature.com/articles/nature12160",
    ],
)
def test_nature_article_doi_rejects(url: str) -> None:
    assert nature_article_doi(url) is None


# ------------------------------------------------------------- pure: Elsevier PII


def test_normalize_pii_forms() -> None:
    assert normalize_pii("S0896-6273(18)30543-9") == CELL_PII
    assert normalize_pii("S0959438817300429") == SD_PII
    assert normalize_pii("s0959438817300429") == SD_PII  # case-insensitive input
    assert normalize_pii("0893608089900208") == SD_OLD_PII  # old 16-digit form
    assert normalize_pii("not-a-pii") is None
    assert normalize_pii("S123") is None
    assert normalize_pii("") is None


@pytest.mark.parametrize(
    "url,expected",
    [
        (CELL_URL, CELL_PII),
        ("https://www.cell.com/neuron/fulltext/S0896-6273%2818%2930543-9", CELL_PII),
        ("https://cell.com/neuron/fulltext/S0896-6273(18)30543-9#bib-1", CELL_PII),
        (SD_OLD_PII_URL, SD_OLD_PII),
        (SD_PII_URL, SD_PII),
        ("https://linkinghub.elsevier.com/retrieve/pii/S0959438817300429", SD_PII),
        (
            "https://www.thelancet.com/journals/lancet/article/PIIS0140-6736(20)30045-3/fulltext",
            "S0140673620300453",
        ),
        ("https://api.elsevier.com/content/article/pii/S0959438817300429", SD_PII),
    ],
)
def test_elsevier_pii_from_url_accepts(url: str, expected: str) -> None:
    assert elsevier_pii_from_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://www.sciencedirect.com/science/article/abs/pii/not-a-pii",  # not a PII shape
        "https://www.sciencedirect.com/science/article/doi/10.1016/x",  # a DOI, not a PII
        "https://example.com/pii/S0959438817300429",  # not an Elsevier host
        NATURE_URL,  # nature.com is not Elsevier
        "https://www.sciencedirect.com/",  # no PII segment
    ],
)
def test_elsevier_pii_from_url_rejects(url: str) -> None:
    assert elsevier_pii_from_url(url) is None


# ------------------------------------------------------------- resolve_landing_page


@pytest.mark.parametrize(
    "url,expected",
    [
        (ACM_URL, ACM_DOI),
        (ACM_URL + "?utm_source=x", ACM_DOI),  # DOI followed by a query string
        ("https://dl.acm.org/doi/10.1145/3442188.3445922/full", ACM_DOI),  # view segment stripped
        (ANNUAL_REVIEWS_URL, ANNUAL_REVIEWS_DOI),
        (NATURE_URL, NATURE_DOI),
    ],
)
async def test_url_derived_identifier_resolves_without_any_fetch(
    settings: Settings, url: str, expected: str
) -> None:
    """A DOI in the URL path or a nature.com article id resolves with no page fetch at all."""
    pii_searcher = FakeAlternativeIdSearcher([pii_hit("10.9999/must-not-be-used")])
    seen: list[httpx.Request] = []
    with mocked_pages({}, seen) as router:
        result = await resolve_landing_page(
            UnresolvedUrl(url=url), settings=settings, alternative_id_searcher=pii_searcher
        )
        fetches = router.calls.call_count  # respx resets router.calls on exit
    assert result.identifier == Identifier(kind=IdKind.DOI, value=expected)
    assert result.fetch_status is None and result.refused is False
    assert fetches == 0 and not seen  # no page fetch happened
    assert pii_searcher.calls == []  # no Crossref lookup either (no PII in these URLs)


@pytest.mark.parametrize(
    "url,pii,expected",
    [
        (CELL_URL, CELL_PII, CELL_DOI),
        (SD_OLD_PII_URL, SD_OLD_PII, SD_OLD_PII_DOI),
        (SD_PII_URL, SD_PII, SD_PII_DOI),
    ],
)
async def test_pii_url_resolves_via_alternative_id_without_fetch(
    settings: Settings, url: str, pii: str, expected: str
) -> None:
    """An Elsevier PII URL resolves through Crossref's alternative-id filter; the page is
    never fetched (these are exactly the Cloudflare-blocked URLs from the live run)."""
    pii_searcher = FakeAlternativeIdSearcher([pii_hit(expected)])
    seen: list[httpx.Request] = []
    with mocked_pages({}, seen) as router:
        result = await resolve_landing_page(
            UnresolvedUrl(url=url), settings=settings, alternative_id_searcher=pii_searcher
        )
        fetches = router.calls.call_count
    assert result.identifier == Identifier(kind=IdKind.DOI, value=expected)
    assert result.fetch_status is None and result.refused is False
    assert fetches == 0 and not seen  # no page fetch
    assert pii_searcher.calls == [(pii, PII_LOOKUP_ROWS)]  # one alternative-id lookup, rows=2


async def test_pii_lookup_with_zero_results_falls_through_to_the_fetch(settings: Settings) -> None:
    pii_searcher = FakeAlternativeIdSearcher([])  # Crossref knows no work for this PII
    searcher = FakeSearcher([])
    seen: list[httpx.Request] = []
    with mocked_pages({SD_PII_URL: html(b"Forbidden", status=403)}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=SD_PII_URL),
            settings=settings,
            searcher=searcher,
            alternative_id_searcher=pii_searcher,
        )
    assert result.identifier is None
    assert pii_searcher.calls == [(SD_PII, PII_LOOKUP_ROWS)]
    assert len(seen) == 1  # fell through to the page fetch
    assert result.refused is True and result.fetch_status == 403
    assert searcher.search_queries == []  # the slug carries no title words


async def test_pii_lookup_with_two_results_is_ambiguous_and_falls_through(
    settings: Settings,
) -> None:
    """rows=2 makes an ambiguous answer visible: two matching works -> no identifier."""
    pii_searcher = FakeAlternativeIdSearcher([pii_hit("10.1016/a"), pii_hit("10.1016/b")])
    seen: list[httpx.Request] = []
    with mocked_pages({SD_PII_URL: html(b"Forbidden", status=403)}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=SD_PII_URL), settings=settings, alternative_id_searcher=pii_searcher
        )
    assert result.identifier is None
    assert pii_searcher.calls == [(SD_PII, PII_LOOKUP_ROWS)]
    assert len(seen) == 1  # fell through to the page fetch


async def test_pii_lookup_crossref_down_falls_through_and_never_raises(
    settings: Settings,
) -> None:
    """Crossref unavailability on the PII lookup must not fail the step: the resolution falls
    through to the existing fetch/meta-tag path."""
    pii_searcher = FakeAlternativeIdSearcher(
        error=SourceUnavailable(SourceName.CROSSREF, 60.0, "circuit breaker open")
    )
    page = (
        b'<html><head><meta name="citation_doi" content="10.1016/j.conb.2017.06.003">'
        b"</head><body>article</body></html>"
    )
    seen: list[httpx.Request] = []
    with mocked_pages({SD_PII_URL: html(page)}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=SD_PII_URL), settings=settings, alternative_id_searcher=pii_searcher
        )
    assert result.identifier == Identifier(kind=IdKind.DOI, value=SD_PII_DOI)  # from the page
    assert pii_searcher.calls == [(SD_PII, PII_LOOKUP_ROWS)]
    assert len(seen) == 1  # the fetch still happened


async def test_pii_url_without_a_searcher_just_fetches(settings: Settings) -> None:
    """No alternative-id searcher wired (e.g. an older client): today's behaviour is kept."""
    seen: list[httpx.Request] = []
    with mocked_pages({SD_PII_URL: html(b"Forbidden", status=403)}, seen):
        result = await resolve_landing_page(UnresolvedUrl(url=SD_PII_URL), settings=settings)
    assert result.identifier is None and result.refused is True
    assert len(seen) == 1


async def test_url_without_any_identifier_still_fetches_and_uses_the_slug_fallback(
    settings: Settings,
) -> None:
    """A URL with no embedded identifier keeps today's behaviour: fetch, refusal detection,
    Crossref bibliographic search over the slug words."""
    searcher = FakeSearcher([])
    pii_searcher = FakeAlternativeIdSearcher([])
    seen: list[httpx.Request] = []
    with mocked_pages({CUREUS_URL_NO_FRAGMENT: html(b"Forbidden", status=403)}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=CUREUS_URL),
            settings=settings,
            searcher=searcher,
            alternative_id_searcher=pii_searcher,
        )
    assert result.identifier is None and result.refused is True
    assert len(seen) == 1  # the page was fetched
    assert pii_searcher.calls == []  # cureus.com is not an Elsevier host: no PII lookup
    assert searcher.search_queries == [CUREUS_SLUG]  # the F1 slug fallback still ran


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/abs/2101.00001",  # arXiv-like path that is not a DOI
        "https://www.nature.com/articles/nature12160/full",  # nature view path
        "https://www.nature.com/subjects/neuroscience",  # nature non-article path
        "https://example.com/articles/nature12160",  # /articles/ on a non-nature host
        "https://www.sciencedirect.com/science/article/abs/pii/not-a-pii",  # invalid PII shape
    ],
)
async def test_negative_urls_still_fetch_the_page(settings: Settings, url: str) -> None:
    """URLs that carry no usable identifier are not resolved from the URL: the page fetch
    happens (and this page yields no identifier)."""
    pii_searcher = FakeAlternativeIdSearcher([pii_hit("10.9999/must-not-be-used")])
    seen: list[httpx.Request] = []
    with mocked_pages({url: html(b"<html><head></head><body>no meta</body></html>")}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=url), settings=settings, alternative_id_searcher=pii_searcher
        )
    assert result.identifier is None
    assert len(seen) == 1  # the page was fetched
    assert pii_searcher.calls == []  # no URL-derived identifier, so no lookup either


# ------------------------------------------------------------- resolve step (db)


@pytest.mark.db
async def test_resolve_step_claims_doi_from_url_without_any_http(
    db_session: AsyncSession, settings: Settings
) -> None:
    """A URL-only placeholder paper whose landing URL embeds the DOI (ACM): the resolve step
    claims the DOI with no HTTP request at all — the page is never fetched, so bot protection
    cannot block it."""
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id, kind=ArtifactKind.LANDING_URL, url=ACM_URL, source=SourceName.HUMAN
        )
    )
    await db_session.flush()
    crossref = FakeCrossref()
    crossref.add(
        SourcePaper(
            source=SourceName.CROSSREF,
            ids=ExternalIds(doi=ACM_DOI),
            title="The ACM paper",
            year=2020,
        )
    )
    step = ResolveStep(clients={SourceName.CROSSREF: crossref}, settings=settings)
    seen: list[httpx.Request] = []
    with mocked_pages({}, seen):
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    assert not seen  # no page fetch, no source HTTP at all
    assert crossref.pii_calls == []
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.doi == ACM_DOI  # claimed from the URL
    assert row.title == "The ACM paper"  # Crossref fill-in (fake, no HTTP)


@pytest.mark.db
async def test_resolve_step_resolves_cell_pii_url_without_fetching_the_page(
    db_session: AsyncSession, settings: Settings
) -> None:
    """The cell.com fulltext URL (Cloudflare-blocked live): the PII is resolved through the
    Crossref alternative-id lookup and the DOI is claimed — no page fetch."""
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id, kind=ArtifactKind.LANDING_URL, url=CELL_URL, source=SourceName.HUMAN
        )
    )
    await db_session.flush()
    crossref = FakeCrossref()
    crossref.add_pii_hit(pii_hit(CELL_DOI))
    crossref.add(
        SourcePaper(
            source=SourceName.CROSSREF,
            ids=ExternalIds(doi=CELL_DOI),
            title="The Neuron paper",
            year=2018,
        )
    )
    step = ResolveStep(clients={SourceName.CROSSREF: crossref}, settings=settings)
    seen: list[httpx.Request] = []
    with mocked_pages({}, seen):
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    assert not seen  # the blocked page was never fetched
    assert crossref.pii_calls == [(CELL_PII, PII_LOOKUP_ROWS)]
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.doi == CELL_DOI
    assert row.title == "The Neuron paper"
