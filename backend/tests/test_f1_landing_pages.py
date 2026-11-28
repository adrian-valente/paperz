"""F1 live-run fixes, part 2: landing pages that block automated access.

Tests for the Crossref bibliographic fallback in ``paperz.pipeline.resolve_url`` (slug parsing,
confident-match rule, refusal/bot-challenge detection, fragment stripping), the Crossref client's
``search_bibliographic``, the ``resolve`` step's use of the fallback (DOI claimed from a confident
match; a refused page with no match raises a permanent, user-facing error), and the runner's
``PermanentStepError`` handling (fail immediately, no retry attempts).
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
import respx
from respx.router import MockRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext, StepName, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourceError,
    SourcePaper,
    UnresolvedUrl,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.base import PermanentStepError, Pipeline
from paperz.pipeline.resolve_url import (
    LandingPageResolution,
    _title_tokens,
    match_title_candidate,
    resolve_landing_page,
    slug_title_phrase,
    token_set_ratio,
)
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.queue.dispatcher import Dispatcher
from paperz.queue.fakes import fake_steps
from paperz.sources.crossref import BASE_URL as CROSSREF_BASE
from paperz.sources.crossref import CrossrefClient
from tests.fixture_support import Harness, key_for, mocked_sources
from tests.test_queue_support import (  # fixture re-export
    TEST_POLL,
    get_item,
    get_paper,
    make_item,
    make_paper,
)
from tests.test_queue_support import db_sm as db_sm

CUREUS_URL = (
    "https://www.cureus.com/articles/32620-humidifier-use-and-prone-positioning-in-a-patient"
    "-with-severe-covid-19-pneumonia-and-endotracheal-tube-impaction-due-to-highly-viscous"
    "-sputum#!/"
)
CUREUS_URL_NO_FRAGMENT = CUREUS_URL.rsplit("#", 1)[0]
CUREUS_HOST = "www.cureus.com"
CUREUS_TITLE = (
    "Humidifier Use and Prone Positioning in a Patient with Severe COVID-19 Pneumonia and "
    "Endotracheal Tube Impaction Due to Highly Viscous Sputum"
)
CUREUS_DOI = "10.7759/cureus.32620"
CUREUS_SLUG = (
    "humidifier use and prone positioning in a patient with severe covid 19 pneumonia and "
    "endotracheal tube impaction due to highly viscous sputum"
)


@contextmanager
def mocked_pages(
    mapping: dict[str, httpx.Response | BaseException],
    seen: list[httpx.Request] | None = None,
) -> Iterator[MockRouter]:
    """Serve ``mapping`` (exact URL -> response or exception) through respx; unknown -> 404."""
    with MockRouter(assert_all_called=False) as router:

        def handler(request: httpx.Request) -> httpx.Response:
            if seen is not None:
                seen.append(request)
            entry = mapping.get(str(request.url))
            if entry is None:
                return httpx.Response(404, json={"error": f"no fixture for {request.url}"})
            if isinstance(entry, BaseException):
                raise entry
            return entry

        router.route().mock(side_effect=handler)
        yield router


def html(
    body: bytes, status: int = 200, content_type: str = "text/html; charset=utf-8"
) -> httpx.Response:
    return httpx.Response(status, content=body, headers={"content-type": content_type})


class FakeSearcher(FakeSourceClient):
    """A Crossref stand-in with ``search_bibliographic``: records queries, returns canned hits."""

    def __init__(self, hits: list[SourcePaper] | None = None) -> None:
        super().__init__(SourceName.CROSSREF)
        self._hits = hits or []
        self.search_queries: list[str] = []

    async def search_bibliographic(self, query: str, *, rows: int = 5) -> list[SourcePaper]:
        self.search_queries.append(query)
        return list(self._hits)


def cureus_hit(**overrides: Any) -> SourcePaper:
    fields: dict[str, Any] = {
        "source": SourceName.CROSSREF,
        "ids": ExternalIds(doi=CUREUS_DOI),
        "title": CUREUS_TITLE,
        "authors": [SourceAuthor(name="Ann Author")],
        "year": 2020,
        "landing_url": "https://www.cureus.com/articles/32620-humidifier-use-and-prone",
    }
    fields.update(overrides)
    return SourcePaper(**fields)


# ------------------------------------------------------------- slug parsing (pure)


def test_slug_title_phrase_strips_id_fragment_and_hyphens() -> None:
    assert slug_title_phrase(CUREUS_URL) == CUREUS_SLUG


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://example.com/articles/12-my-title-here", "my title here"),
        ("https://example.com/papers/12-some-title-here.html", "some title here"),
        ("https://example.com/a/1-my-title-here?utm_source=x#frag", "my title here"),
        ("https://example.com/journal/article/42", None),  # numeric-only segment
        ("https://example.com/x/a-b", None),  # too few words
        ("https://example.com/", None),
    ],
)
def test_slug_title_phrase_cases(url: str, expected: str | None) -> None:
    assert slug_title_phrase(url) == expected


def test_parse_identifier_strips_fragment_from_bare_doi() -> None:
    """A fragment anchor copied along with a bare pasted DOI is not part of the DOI
    (F1 review nit, fixed in ``identifiers._parse_bare``)."""
    from paperz.pipeline.identifiers import parse_identifier

    parsed = parse_identifier("10.7759/cureus.32620#ref-1")
    assert isinstance(parsed, Identifier)
    assert parsed.kind is IdKind.DOI and parsed.value == "10.7759/cureus.32620"
    # URL forms keep working (urlsplit separates the fragment there).
    parsed_url = parse_identifier("https://doi.org/10.7759/cureus.32620#!/")
    assert isinstance(parsed_url, Identifier)
    assert parsed_url.kind is IdKind.DOI and parsed_url.value == "10.7759/cureus.32620"


# ------------------------------------------------------------- matching rule (pure)


def test_token_set_ratio_subset_scores_one() -> None:
    slug = _title_tokens(CUREUS_SLUG)
    title = _title_tokens(CUREUS_TITLE)
    assert token_set_ratio(slug, title) == 1.0  # slug tokens are a subset of the title's
    assert token_set_ratio(frozenset({"a", "b"}), frozenset({"c", "d"})) == 0.0
    assert token_set_ratio(frozenset(), frozenset({"a"})) == 0.0


def test_match_title_candidate_accepts_confident_doi_match() -> None:
    hit = cureus_hit()
    assert match_title_candidate(CUREUS_SLUG, [hit], CUREUS_HOST) == hit


def test_match_title_candidate_rejects_generic_subset_title() -> None:
    """A short generic title that is a token-subset of the slug ("COVID-19 Pneumonia" covers only
    3 of the slug's ~14 tokens) is NOT confident, even listed first and on the same host — the
    real full-title hit wins (F1 review fix: slug-side coverage is required too)."""
    generic = cureus_hit(ids=ExternalIds(doi="10.9999/generic-review"), title="COVID-19 Pneumonia")
    assert match_title_candidate(CUREUS_SLUG, [generic], CUREUS_HOST) is None
    match = match_title_candidate(CUREUS_SLUG, [generic, cureus_hit()], CUREUS_HOST)
    assert match is not None and match.ids.doi == CUREUS_DOI


def test_match_title_candidate_prefers_host_consistent_candidate() -> None:
    """The host check is a bonus: among confident matches, the one whose landing URL is on the
    pasted page's registrable domain wins even with a slightly lower ratio."""
    other_host = cureus_hit(
        ids=ExternalIds(doi="10.9999/other"),
        title=CUREUS_TITLE + " Part",  # one extra token: still confident (14/15 >= 0.9)
        landing_url="https://other.example.com/articles/1",
    )
    same_host = cureus_hit()
    best = match_title_candidate(CUREUS_SLUG, [other_host, same_host], CUREUS_HOST)
    assert best is not None and best.ids.doi == CUREUS_DOI


def test_match_title_candidate_still_matches_truncated_slug() -> None:
    """Publishers truncate long URLs: a slug covering only the first words of the title still
    matches the full title (slug-side coverage 1.0, min-ratio 1.0)."""
    short_slug = "humidifier use and prone positioning in a patient with severe covid"
    match = match_title_candidate(short_slug, [cureus_hit()], CUREUS_HOST)
    assert match is not None and match.ids.doi == CUREUS_DOI


def test_match_title_candidate_rejects_low_ratio_and_missing_doi() -> None:
    unrelated = cureus_hit(
        ids=ExternalIds(doi="10.9999/unrelated"),
        title="A completely different study about something else entirely",
    )
    assert match_title_candidate(CUREUS_SLUG, [unrelated], CUREUS_HOST) is None
    no_doi = cureus_hit(ids=ExternalIds())
    assert match_title_candidate(CUREUS_SLUG, [no_doi], CUREUS_HOST) is None


# ------------------------------------------------------------- resolve_landing_page


async def test_resolve_landing_page_403_falls_back_to_crossref_search(
    settings: Settings,
) -> None:
    """The live-run case: the landing page answers 403 (bot protection); the Crossref
    bibliographic search over the slug words finds the confident match and its DOI wins."""
    searcher = FakeSearcher([cureus_hit()])
    seen: list[httpx.Request] = []
    with mocked_pages({CUREUS_URL_NO_FRAGMENT: html(b"Forbidden", status=403)}, seen):
        result = await resolve_landing_page(
            UnresolvedUrl(url=CUREUS_URL), settings=settings, searcher=searcher
        )
    assert isinstance(result, LandingPageResolution)
    assert result.identifier == Identifier(kind=IdKind.DOI, value=CUREUS_DOI)
    assert result.refused is True
    assert result.fetch_status == 403
    assert result.host == CUREUS_HOST
    # The fragment was stripped before fetching: the request URL carries no "#".
    assert seen and all("#" not in str(request.url) for request in seen)
    # The search ran with the slug's title words.
    assert searcher.search_queries == [CUREUS_SLUG]


async def test_resolve_landing_page_403_without_confident_match_reports_refusal(
    settings: Settings,
) -> None:
    searcher = FakeSearcher([])  # nothing found
    with mocked_pages({CUREUS_URL_NO_FRAGMENT: html(b"Forbidden", status=403)}):
        result = await resolve_landing_page(
            UnresolvedUrl(url=CUREUS_URL), settings=settings, searcher=searcher
        )
    assert result.identifier is None
    assert result.refused is True and result.fetch_status == 403
    assert searcher.search_queries == [CUREUS_SLUG]  # the fallback was attempted


async def test_resolve_landing_page_detects_bot_challenge_page(settings: Settings) -> None:
    challenge = (
        b"<html><head><title>Just a moment...</title></head><body>Cloudflare Ray ID: check "
        b"your browser - verify you are human</body></html>"
    )
    searcher = FakeSearcher([cureus_hit()])
    with mocked_pages({CUREUS_URL_NO_FRAGMENT: html(challenge)}):
        result = await resolve_landing_page(
            UnresolvedUrl(url=CUREUS_URL), settings=settings, searcher=searcher
        )
    assert result.refused is True  # a 200 challenge page still counts as refused
    assert result.identifier == Identifier(kind=IdKind.DOI, value=CUREUS_DOI)


async def test_resolve_landing_page_prefers_meta_tags_and_skips_search(
    settings: Settings,
) -> None:
    page = (
        b'<html><head><meta name="citation_doi" content="10.1038/s41586-017-0001-x">'
        b"</head><body>real article</body></html>"
    )
    url = "https://www.nature.com/articles/s41586-017-0001-x"
    searcher = FakeSearcher([cureus_hit()])
    with mocked_pages({url: html(page)}):
        result = await resolve_landing_page(
            UnresolvedUrl(url=url), settings=settings, searcher=searcher
        )
    assert result.identifier == Identifier(kind=IdKind.DOI, value="10.1038/s41586-017-0001-x")
    assert result.refused is False
    assert searcher.search_queries == []  # no fallback needed


async def test_resolve_landing_page_404_still_tries_the_title_fallback(
    settings: Settings,
) -> None:
    searcher = FakeSearcher([cureus_hit()])
    with mocked_pages({CUREUS_URL_NO_FRAGMENT: html(b"gone", status=404)}):
        result = await resolve_landing_page(
            UnresolvedUrl(url=CUREUS_URL), settings=settings, searcher=searcher
        )
    assert result.identifier == Identifier(kind=IdKind.DOI, value=CUREUS_DOI)
    assert result.refused is False  # a plain 404 is not a refusal


async def test_resolve_landing_page_refuses_private_url_without_fetching(
    settings: Settings,
) -> None:
    searcher = FakeSearcher([cureus_hit()])
    with mocked_pages({}) as router:
        result = await resolve_landing_page(
            UnresolvedUrl(url="http://169.254.169.254/latest/meta-data"),
            settings=settings,
            searcher=searcher,
        )
    assert result.identifier is None and result.refused is False
    assert router.calls.call_count == 0
    assert searcher.search_queries == []  # SSRF-rejected URLs never reach the fallback


# ------------------------------------------------------------- Crossref search client


async def test_crossref_search_bibliographic_parses_hits() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF), contact_email="dev@example.com")
    query = "humidifier use and prone positioning"
    url = (
        f"{CROSSREF_BASE}/works?query.bibliographic={query.replace(' ', '%20')}"
        f"&rows=5&mailto=dev@example.com"
    )
    body = {
        "status": "ok",
        "message": {
            "items": [
                {
                    "DOI": "10.7759/CUREUS.32620",
                    "title": [CUREUS_TITLE],
                    "author": [{"given": "Ann", "family": "Author"}],
                    "issued": {"date-parts": [[2020, 6, 1]]},
                    "container-title": ["Cureus"],
                    "URL": "https://doi.org/10.7759/cureus.32620",
                    "resource": {"primary": {"URL": "https://www.cureus.com/articles/32620"}},
                },
                {"title": ["No DOI here"]},  # skipped: cannot continue resolution without a DOI
                {
                    "DOI": "10.9999/other",
                    "title": ["Other work"],
                    "URL": "https://doi.org/10.9999/other",
                },
            ]
        },
    }
    seen: list[httpx.Request] = []
    with mocked_sources(
        [], inspect=seen.append, extra={key_for("GET", url): httpx.Response(200, json=body)}
    ):
        hits = await crossref.search_bibliographic(query, rows=5)
    assert [p.ids.doi for p in hits] == ["10.7759/cureus.32620", "10.9999/other"]
    assert hits[0].title == CUREUS_TITLE
    assert hits[0].landing_url == "https://www.cureus.com/articles/32620"  # publisher page
    assert hits[0].year == 2020 and hits[0].venue == "Cureus"
    assert hits[1].landing_url == "https://doi.org/10.9999/other"  # URL fallback
    assert seen[0].url.params["mailto"] == "dev@example.com"  # polite pool
    assert seen[0].url.params["rows"] == "5"
    await h.aclose()


async def test_crossref_search_bibliographic_404_returns_empty() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    url = f"{CROSSREF_BASE}/works?query.bibliographic=nothing&rows=5"
    with mocked_sources([], extra={key_for("GET", url): httpx.Response(404, json={})}):
        assert await crossref.search_bibliographic("nothing") == []
    await h.aclose()


async def test_crossref_search_bibliographic_other_400_is_an_error() -> None:
    h = Harness()
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    url = f"{CROSSREF_BASE}/works?query.bibliographic=x&rows=5"
    with (
        mocked_sources([], extra={key_for("GET", url): httpx.Response(400, json={"error": "bad"})}),
        pytest.raises(SourceError, match="HTTP 400"),
    ):
        await crossref.search_bibliographic("x")
    await h.aclose()


# ------------------------------------------------------------- resolve step (db)


def make_ctx(session: AsyncSession, paper_id: uuid.UUID, *, depth: int = 0) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=None,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


@pytest.mark.db
async def test_resolve_blocked_landing_page_falls_back_to_crossref_doi(
    db_session: AsyncSession, settings: Settings
) -> None:
    """403 landing page + a confident Crossref title match -> the found DOI is claimed on the
    paper and resolution continues with the fill-in sources."""
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url=CUREUS_URL,
            source=SourceName.HUMAN,
        )
    )
    await db_session.flush()
    searcher = FakeSearcher([cureus_hit()])
    searcher.add(
        SourcePaper(
            source=SourceName.CROSSREF,
            ids=ExternalIds(doi=CUREUS_DOI),
            title="Humidifier use and prone positioning (cureus record)",
            authors=[SourceAuthor(name="Ann Author")],
            year=2020,
            venue="Cureus",
        )
    )
    step = ResolveStep(clients={SourceName.CROSSREF: searcher}, settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(CUREUS_URL_NO_FRAGMENT).mock(return_value=html(b"Forbidden", status=403))
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.doi == CUREUS_DOI  # claimed from the confident Crossref match
    assert row.title is not None and "Humidifier" in row.title  # from the Crossref fill-in
    assert searcher.search_queries == [CUREUS_SLUG]  # the slug search ran


@pytest.mark.db
async def test_resolve_blocked_landing_page_without_match_fails_permanently_with_clear_error(
    db_session: AsyncSession, settings: Settings
) -> None:
    """403 + no confident match: a permanent failure with a user-facing message (no pointless
    retries of a 403), not the old ValueError text."""
    paper = Paper(status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.LANDING_URL,
            url=CUREUS_URL,
            source=SourceName.HUMAN,
        )
    )
    await db_session.flush()
    searcher = FakeSearcher([])  # Crossref finds nothing confident
    step = ResolveStep(clients={SourceName.CROSSREF: searcher}, settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(CUREUS_URL_NO_FRAGMENT).mock(return_value=html(b"Forbidden", status=403))
        with pytest.raises(PermanentStepError) as excinfo:
            await step.run(make_ctx(db_session, paper.id))
    message = str(excinfo.value)
    assert "www.cureus.com refused automated access (HTTP 403)" in message
    assert "no confident match was found by title" in message
    assert "add this paper by DOI instead" in message


# ------------------------------------------------------------- runner (db)


@pytest.mark.db
async def test_permanent_step_error_fails_the_item_immediately_without_retries(
    db_sm: async_sessionmaker[AsyncSession],
) -> None:
    """A ``PermanentStepError`` fails the item on the first attempt: ``attempts`` stays 0, no
    backoff is scheduled, and the step is not re-run (unlike a plain exception, which retries
    ``MAX_ATTEMPTS`` times)."""
    async with db_sm() as session, session.begin():
        paper = await make_paper(session)
        item = await make_item(session, paper)

    calls: list[StepName] = []

    async def blocked(ctx: StepContext) -> StepResult:
        calls.append(StepName.RESOLVE)
        raise PermanentStepError(
            "www.cureus.com refused automated access (HTTP 403) and no confident match was found "
            "by title; add this paper by DOI instead"
        )

    steps = fake_steps(resolve=blocked)
    pipeline = Pipeline(steps)
    dispatcher = Dispatcher(db_sm, pipeline, TEST_POLL)
    item_id = await dispatcher.claim_next()
    assert item_id is not None
    result = await dispatcher.process_claimed(item_id)
    assert result is QueueItemState.FAILED
    async with db_sm() as session:
        fresh = await get_item(session, item.id)
        assert fresh.state is QueueItemState.FAILED
        assert fresh.attempts == 0  # no attempt consumed
        assert fresh.not_before is None  # no backoff scheduled
        assert fresh.finished_at is not None
        assert "refused automated access (HTTP 403)" in (fresh.last_error or "")
        assert "PermanentStepError" in (fresh.last_error or "")
        paper_row = await get_paper(session, paper.id)
        assert paper_row.status is PaperStatus.FAILED
    assert calls == [StepName.RESOLVE]  # the step ran exactly once
