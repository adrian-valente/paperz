"""F1 live-run fixes, part 1: S2's ``400 {"error": "No valid paper ids given"}`` means *none* of
the batch's ids is known — a "not found" answer, not an error.

Tests cover the S2 client (all-unknown batch -> all-``None`` results, *not* negative-cached so a
later request can succeed; per-id ``null`` entries of 200 batches still are; other 400s stay
permanent errors), the T12a mock (same 400 for an all-unknown batch), and the
``resolve``/``explore`` steps (an S2 400 for a bioRxiv DOI is filled in by bioRxiv/Crossref; a
permanent S2 error does not fail the step while another source yields metadata).
"""

import json
import uuid
from typing import Any, cast

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourceError,
    SourcePaper,
    SourceUnavailable,
)
from paperz.core.settings import Settings
from paperz.devtools.mock_sources import S2_GRAPH_PREFIX, S2_HOST, create_app
from paperz.models.papers import Paper
from paperz.pipeline.steps.explore import ExploreStep
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources.biorxiv import BiorxivClient
from paperz.sources.semantic_scholar import BATCH_FIELDS, PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

S2_BASE = "https://api.semanticscholar.org/graph/v1"
BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"
BIORXIV_DOI = "10.1101/2020.04.28.066217"  # the DOI from the live-run failure
KNOWN_NATURE_DOI = Identifier(kind=IdKind.DOI, value="10.1038/nature09634")

UNKNOWN_IDS = [
    Identifier(kind=IdKind.DOI, value="10.9999/unknown-1"),
    Identifier(kind=IdKind.DOI, value="10.9999/unknown-2"),
    Identifier(kind=IdKind.ARXIV, value="9999.99999"),
]


def no_valid_ids_response(message: str = "No valid paper ids given") -> httpx.Response:
    return httpx.Response(400, json={"error": message})


def make_s2(h: Harness, *, cache: bool = False) -> SemanticScholarClient:
    kwargs: dict[str, Any] = {"cache": h.cache} if cache else {}
    return SemanticScholarClient(h.source_http(SourceName.S2), **kwargs)


async def test_batch_400_no_valid_ids_returns_all_none_without_retrying() -> None:
    """An all-unknown batch is "not found", not an error: one POST, all-None results, no retry
    (the HTTP layer already treats 400 as definitive)."""
    h = Harness()
    s2 = make_s2(h)
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("POST", BATCH_URL): no_valid_ids_response()},
    ):
        results = await s2.get_papers(UNKNOWN_IDS)
    assert results == [None] * len(UNKNOWN_IDS)
    batch_calls = [r for r in seen if r.url.path == "/graph/v1/paper/batch"]
    assert len(batch_calls) == 1  # a single request: the 400 is not retried
    await h.aclose()


async def test_batch_400_matching_is_case_insensitive_substring() -> None:
    h = Harness()
    s2 = make_s2(h)
    with mocked_sources(
        [],
        extra={key_for("POST", BATCH_URL): no_valid_ids_response("NO VALID PAPER IDS GIVEN!")},
    ):
        results = await s2.get_papers(UNKNOWN_IDS[:1])
    assert results == [None]
    await h.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400, json={"error": "Invalid fields: nope"}),
        httpx.Response(
            400, content=b"<html>bad request</html>", headers={"content-type": "text/html"}
        ),
        httpx.Response(400, json={"message": "No valid paper ids given"}),
    ],
    ids=["other-400-json", "400-non-json", "400-wrong-field"],
)
async def test_other_400s_stay_permanent_errors(response: httpx.Response) -> None:
    h = Harness()
    s2 = make_s2(h)
    with (
        mocked_sources([], extra={key_for("POST", BATCH_URL): response}),
        pytest.raises(SourceError, match="HTTP 400"),
    ):
        await s2.get_papers(UNKNOWN_IDS[:1])
    await h.aclose()


async def test_all_unknown_batch_returns_none_but_does_not_negative_cache() -> None:
    """The 400 "No valid paper ids given" maps the chunk to all-``None`` but leaves the cache
    untouched (the 400 only says none of the batch's ids was known), so a later request is
    issued and can succeed — no permanent poisoning of well-formed ids (F1 review fix)."""
    h = Harness()
    s2 = make_s2(h, cache=True)
    with mocked_sources([], extra={key_for("POST", BATCH_URL): no_valid_ids_response()}):
        results = await s2.get_papers(UNKNOWN_IDS)
    assert results == [None] * len(UNKNOWN_IDS)
    # A later 200 batch containing the same id is actually requested and returns the paper.
    positive = httpx.Response(
        200,
        json=[
            {
                "paperId": "0" * 40,
                "title": "Now known",
                "externalIds": {"DOI": UNKNOWN_IDS[0].value},
                "references": [],
            },
            None,
            None,
        ],
    )
    seen: list[httpx.Request] = []
    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): positive}):
        again = await s2.get_papers(UNKNOWN_IDS)
    assert again[0] is not None and again[0].title == "Now known"
    assert again[1:] == [None, None]
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] != []  # HTTP happened
    # ... and only the per-id null entries of the 200 are negative-cached now:
    seen.clear()
    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): positive}):
        third = await s2.get_papers(UNKNOWN_IDS)
    assert third[0] is not None and third[1:] == [None, None]
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []  # all cached now
    await h.aclose()


async def test_mixed_batch_200_null_entries_are_negative_cached_per_id() -> None:
    """Unchanged behaviour: a ``null`` entry inside a 200 batch *is* a definitive per-id answer
    and is negative-cached (only the 400 path skips caching)."""
    h = Harness()
    s2 = make_s2(h, cache=True)
    mixed = httpx.Response(
        200,
        json=[
            None,
            {
                "paperId": "0" * 40,
                "title": "Known",
                "externalIds": {"DOI": "10.1038/nature09634"},
                "references": [],
            },
        ],
    )
    with mocked_sources([], extra={key_for("POST", BATCH_URL): mixed}):
        results = await s2.get_papers([UNKNOWN_IDS[0], KNOWN_NATURE_DOI])
    assert results[0] is None and results[1] is not None
    seen: list[httpx.Request] = []
    with mocked_sources([], inspect=seen.append, extra={key_for("POST", BATCH_URL): mixed}):
        again = await s2.get_papers([UNKNOWN_IDS[0], KNOWN_NATURE_DOI])
    assert again[0] is None and again[1] is not None
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] == []  # both cached
    await h.aclose()


async def test_get_paper_400_no_valid_ids_returns_none_without_caching() -> None:
    h = Harness()
    s2 = make_s2(h, cache=True)
    url = f"{S2_BASE}/paper/DOI:10.9999/unknown-1?fields={PAPER_FIELDS}"
    with mocked_sources([], extra={key_for("GET", url): no_valid_ids_response()}):
        assert await s2.get_paper(UNKNOWN_IDS[0]) is None
    seen: list[httpx.Request] = []
    with mocked_sources(
        [], inspect=seen.append, extra={key_for("GET", url): no_valid_ids_response()}
    ):
        assert await s2.get_paper(UNKNOWN_IDS[0]) is None
    # Not cached: the second lookup went out over HTTP again.
    assert [r for r in seen if r.url.host == "api.semanticscholar.org"] != []
    await h.aclose()


# --- the T12a mock reproduces the 400 -------------------------------------------------


async def test_mock_s2_batch_with_all_unknown_ids_returns_the_real_400() -> None:
    """Non-synthetic mock mode: a POST /paper/batch whose ids all lack a recorded paper fixture
    gets the live API's ``400 {"error": "No valid paper ids given"}`` instead of the recorded
    batch fixture."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://mock.test") as client:
        response = await client.post(
            f"/_/{S2_HOST}{S2_GRAPH_PREFIX}batch?fields=title",
            json={"ids": ["DOI:10.9999/nope-1", "arXiv:9999.99999"]},
        )
        assert response.status_code == 400
        assert response.json() == {"error": "No valid paper ids given"}
        # A batch with at least one known id still gets the recorded fixture (its query string
        # is part of the fixture key).
        recorded_query = (
            "fields=title%2Cauthors%2Cyear%2Cvenue%2Cabstract%2CexternalIds%2CopenAccessPdf"
            "%2Curl%2CpublicationDate%2CreferenceCount"
        )
        ok = await client.post(
            f"/_/{S2_HOST}{S2_GRAPH_PREFIX}batch?{recorded_query}",
            json={"ids": ["DOI:10.1038/nature12373", "arXiv:1706.03762"]},
        )
        assert ok.status_code == 200
        assert isinstance(ok.json(), list) and len(ok.json()) == 2


# --- the resolve / explore steps (db) ------------------------------------------------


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
async def test_resolve_fills_in_from_biorxiv_when_s2_says_no_valid_paper_ids(
    db_session: AsyncSession, settings: Settings
) -> None:
    """The live-run case: adding bioRxiv DOI 10.1101/2020.04.28.066217 made S2's batch answer
    400 "No valid paper ids given"; resolve must continue with bioRxiv/Crossref and the paper
    ends up with title, authors, etc. from bioRxiv."""
    paper = Paper(doi=BIORXIV_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()

    h = Harness()
    s2 = make_s2(h)
    biorxiv = BiorxivClient(h.source_http(SourceName.BIORXIV))
    step = ResolveStep(clients={SourceName.S2: s2, SourceName.BIORXIV: biorxiv}, settings=settings)
    with mocked_sources(
        [SourceName.BIORXIV],
        extra={key_for("POST", BATCH_URL): no_valid_ids_response()},
    ):
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.doi == BIORXIV_DOI
    assert row.title  # filled by bioRxiv, not left Untitled
    assert row.field_sources is not None and row.field_sources.get("title") == SourceName.BIORXIV
    await h.aclose()


class _PermanentErrorS2(FakeSourceClient):
    """S2 failing with a permanent (non-retryable) error, e.g. a 400 the client does not map."""

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        raise SourceError(SourceName.S2, "POST /paper/batch -> HTTP 400")


class _UnavailableS2(FakeSourceClient):
    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        raise SourceUnavailable(SourceName.S2, retry_after_s=30.0)


@pytest.mark.db
async def test_resolve_continues_with_fillins_when_s2_fails_permanently(
    db_session: AsyncSession, settings: Settings
) -> None:
    """A permanent S2 error for the seed paper is logged and does not fail the step: Crossref
    still provides the metadata (F1)."""
    doi = "10.5555/f1-seed"
    paper = Paper(doi=doi, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    crossref = FakeSourceClient(
        SourceName.CROSSREF,
        [
            SourcePaper(
                source=SourceName.CROSSREF,
                ids=ExternalIds(doi=doi),
                title="Crossref title",
                authors=[SourceAuthor(name="Ann Author")],
                year=2021,
                venue="Crossref venue",
                abstract="Crossref abstract",
                landing_url=f"https://doi.org/{doi}",
            )
        ],
    )
    step = ResolveStep(
        clients={SourceName.S2: _PermanentErrorS2(SourceName.S2), SourceName.CROSSREF: crossref},
        settings=settings,
    )
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.title == "Crossref title"
    assert row.venue == "Crossref venue"
    assert row.abstract == "Crossref abstract"
    assert row.field_sources is not None and row.field_sources.get("title") == SourceName.CROSSREF


@pytest.mark.db
async def test_resolve_still_propagates_source_unavailable(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Transient unavailability keeps the runner's defer behaviour — unchanged by the F1 fix."""
    paper = Paper(doi="10.5555/f1-unavail", status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(clients={SourceName.S2: _UnavailableS2(SourceName.S2)}, settings=settings)
    with pytest.raises(SourceUnavailable):
        await step.run(make_ctx(db_session, paper.id))


@pytest.mark.db
async def test_explore_prefetch_survives_an_all_unknown_s2_chunk(
    db_session: AsyncSession, settings: Settings
) -> None:
    """The explore prefetch path: a prefetch chunk whose ids are all unknown to S2 (the 400
    case) must not fail the explore step — the client returns Nones, the cited paper is still
    enqueued, and it resolves individually later."""
    from paperz.models.papers import Citation

    h = Harness()
    s2 = make_s2(h)
    seed = Paper(doi="10.5555/f1-explore", status=PaperStatus.READY, min_depth=0)
    stub = Paper(doi="10.9999/unknown-1", status=PaperStatus.QUEUED, min_depth=1)
    db_session.add_all([seed, stub])
    await db_session.flush()
    db_session.add(Citation(citing_id=seed.id, cited_id=stub.id, sources=[SourceName.S2.value]))
    await db_session.flush()
    ctx = make_ctx(db_session, seed.id, depth=0)
    step = ExploreStep(clients={SourceName.S2: s2})
    seen: list[httpx.Request] = []
    with mocked_sources(
        [],
        inspect=seen.append,
        extra={key_for("POST", BATCH_URL): no_valid_ids_response()},
    ):
        result = await step.run(ctx)
    assert result.outcome == "continue"
    batch_calls = [r for r in seen if r.url.path == "/graph/v1/paper/batch"]
    assert len(batch_calls) == 1  # the prefetch did happen, and the 400 did not raise
    assert json.loads(batch_calls[0].content) == {"ids": ["DOI:10.9999/unknown-1"]}
    enqueuer = cast("RecordingEnqueuer", ctx.enqueue)
    assert stub.id in enqueuer.items, "the cited paper is still enqueued for individual resolution"
    await h.aclose()
