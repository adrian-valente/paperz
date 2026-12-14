"""Tests for the periodic ``reference-search`` job (``paperz.queue.reference_search``): the
run's lock, order, budgets, stop rules (the regression: S2 unavailable makes **no** Crossref
call and leaves every edge pending; a later run resolves them), the attempt cap, the
``refsearch:`` cache, the merge/self rules, the metadata fetch after linking, the
``ReferencesChanged`` event, and the NULL→pending marking. In-memory fakes and respx only — no
live network, and the clock is fake, so nothing ever sleeps.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.events import ReferencesChanged
from paperz.contracts.fakes import (
    FakeSourceClient,
    FakeTitleMatchSourceClient,
    RecordingPublisher,
)
from paperz.contracts.sources import ExternalIds, SourcePaper, SourceUnavailable
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.queue.reference_search import (
    MAX_SEARCH_ATTEMPTS,
    REFERENCE_SEARCH_LOCK_KEY,
    mark_library_raw_edges_pending,
    run_reference_search,
    select_pending_edges,
)
from tests.fixture_support import FakeClock, Harness, mocked_sources
from tests.test_reference_resolution import (
    COLA_TITLE,
    GPT_TITLE,
    cr_item,
    cr_works_body,
    crossref_search_key,
    edges_of,
    make_citing,
    make_harness_clients,
    s2_body,
    s2_match_key,
)

pytestmark = pytest.mark.db

ARXIV_ID = "2101.00001"


class FakeCrossref(FakeSourceClient):
    """A Crossref fake with ``search_bibliographic``: canned works per query."""

    def __init__(self, works: dict[str, list[SourcePaper]] | None = None) -> None:
        super().__init__(SourceName.CROSSREF)
        self.works = works or {}
        self.queries: list[str] = []

    async def search_bibliographic(self, query: str, *, rows: int = 5) -> list[SourcePaper]:
        self.queries.append(query)
        return self.works.get(query, [])


class UnavailableCrossref(FakeCrossref):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    async def search_bibliographic(self, query: str, *, rows: int = 5) -> list[SourcePaper]:
        self.attempts += 1
        raise SourceUnavailable(SourceName.CROSSREF, 60.0)


def s2_paper(title: str, *, year: int, author: str, s2_id: str, doi: str) -> SourcePaper:
    from paperz.contracts.sources import SourceAuthor

    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=doi, s2_id=s2_id),
        title=title,
        authors=[SourceAuthor(name=author)],
        year=year,
    )


async def add_pending_edge(
    db_session: AsyncSession,
    citing: Paper,
    raw: str,
    *,
    raw_title: str | None = None,
    raw_year: int | None = None,
    raw_url: str | None = None,
    attempts: int = 0,
) -> Citation:
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=raw,
        sources=["grobid"],
        contexts=[],
        raw_title=raw_title,
        raw_year=raw_year,
        raw_url=raw_url,
        search_status=ReferenceSearchStatus.PENDING,
        search_attempts=attempts,
    )
    db_session.add(edge)
    await db_session.flush()
    return edge


def fake_clients(
    s2: FakeSourceClient | None = None, crossref: FakeCrossref | None = None
) -> dict[SourceName, Any]:
    return {
        SourceName.S2: s2 if s2 is not None else FakeTitleMatchSourceClient(SourceName.S2),
        SourceName.CROSSREF: crossref if crossref is not None else FakeCrossref(),
    }


# --- no pending edges: one cheap query, lock released ---------------------------------------


async def test_run_with_no_pending_edges_is_one_cheap_query(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    stats = await run_reference_search(db_session, clients=fake_clients())
    assert stats.lock_held_elsewhere is False
    assert stats.edges == 0 and stats.papers == 0 and stats.pending_left == 0
    assert stats.queries == 0
    # the lock was released: a second run works
    stats2 = await run_reference_search(db_session, clients=fake_clients())
    assert stats2.lock_held_elsewhere is False
    assert citing.id is not None


# --- the regression: S2 unavailable at the first search -> no Crossref, all pending; a later
# run resolves them


async def test_s2_unavailable_stops_run_without_crossref_and_later_run_resolves(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    await add_pending_edge(
        db_session, citing, f"{GPT_TITLE}. (2018).", raw_title=GPT_TITLE, raw_year=2018
    )
    h = Harness()
    await h.breaker.trip(SourceName.S2, h.clock() + timedelta(minutes=10))
    await h.breaker.trip(SourceName.CROSSREF, h.clock() + timedelta(minutes=10))
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    publisher = RecordingPublisher()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        stats = await run_reference_search(
            db_session,
            clients=make_harness_clients(h),
            cache=h.cache,
            publish=publisher,
        )
    assert stats.stop_reason == "s2"
    assert stats.linked_s2 == 0 and stats.no_match == 0
    assert stats.pending_left == 2  # every edge stays pending
    assert (
        requests == []
    )  # the open breakers raised before any HTTP: no S2 search, NO Crossref call
    assert publisher.events == []
    edges = await edges_of(db_session, citing.id)
    assert all(
        e.cited_id is None and e.search_status == ReferenceSearchStatus.PENDING for e in edges
    )

    # A later run (S2 back up) resolves them by title search.
    h2 = Harness()
    extra = {
        s2_match_key(COLA_TITLE): httpx.Response(
            200,
            json=s2_body(
                COLA_TITLE,
                year=2018,
                author="Alex Warstadt",
                s2_id="c01a" * 10,
                doi="10.48550/arxiv.1805.12471",
            ),
        ),
        s2_match_key(GPT_TITLE): httpx.Response(
            200,
            json=s2_body(
                GPT_TITLE, year=2018, author="Jacob Devlin", s2_id="ef" * 20, doi="10.5555/gpt"
            ),
        ),
    }
    requests2: list[httpx.Request] = []

    def inspect2(request: httpx.Request) -> None:
        requests2.append(request)

    publisher2 = RecordingPublisher()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra, inspect=inspect2):
        stats2 = await run_reference_search(
            db_session,
            clients=make_harness_clients(h2),
            cache=h2.cache,
            publish=publisher2,
        )
    await h.aclose()
    await h2.aclose()
    assert stats2.stop_reason is None
    assert stats2.linked_s2 == 2 and stats2.pending_left == 0
    # S2 answered with a confident match: Crossref was never *searched* (the /works/<doi> calls
    # afterwards are the post-link metadata fetch, not title searches)
    assert not [r for r in requests2 if "query.bibliographic" in str(r.url)]
    edges = await edges_of(db_session, citing.id)
    assert all(e.cited_id is not None and e.search_status is None for e in edges)
    assert {e.search_attempts for e in edges} == {1}
    assert all(e.searched_at is not None for e in edges)
    # one event per citing paper whose edges changed
    assert [e for e in publisher2.events if isinstance(e, ReferencesChanged)] == [
        ReferencesChanged(paper_id=citing.id)
    ]


# --- Crossref only when S2 answered with no confident match -------------------------------


async def test_crossref_queried_only_after_s2_answered_no_match(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{GPT_TITLE}. (2018).", raw_title=GPT_TITLE, raw_year=2018
    )
    h = Harness()
    extra = {
        # S2 has no match (404 = its "no match" answer)
        crossref_search_key(GPT_TITLE): httpx.Response(
            200,
            json=cr_works_body([cr_item(GPT_TITLE, year=2018, family="Devlin", doi="10.5555/gpt")]),
        ),
    }
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra, inspect=inspect):
        stats = await run_reference_search(
            db_session, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.linked_s2 == 0 and stats.linked_crossref == 1
    assert stats.queries == 2  # one S2 search/match + one Crossref bibliographic query
    biblio = [r for r in requests if "query.bibliographic" in str(r.url)]
    assert len(biblio) == 1  # the only Crossref *search*; the DOI lookup afterwards is the
    # post-link metadata fetch, not a title search
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id is not None
    assert "crossref" in edges[0].sources


async def test_crossref_sourceunavailable_stops_the_run(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    s2 = FakeTitleMatchSourceClient(SourceName.S2)  # search_match -> None: S2 answered, no match
    crossref = UnavailableCrossref()
    stats = await run_reference_search(db_session, clients=fake_clients(s2, crossref), cache=None)
    assert stats.stop_reason == "crossref"
    assert crossref.attempts == 1
    assert stats.linked_crossref == 0 and stats.pending_left == 1
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.cited_id is None and edge.search_status == ReferenceSearchStatus.PENDING
    assert edge.search_attempts == 0  # no decision was made: the edge stays pending untouched


async def test_permanent_source_error_counts_as_no_answer(
    db_session: AsyncSession,
) -> None:
    """A permanent S2 error is not unavailability: the run continues, S2 contributed no answer,
    so Crossref is not queried either (S2 did not answer), and the edge stays pending."""
    from paperz.contracts.sources import SourceError

    class BrokenS2(FakeTitleMatchSourceClient):
        async def search_match(self, query: str) -> SourcePaper | None:
            self.queries.append(query)
            raise SourceError(SourceName.S2, "HTTP 500")

    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    s2 = BrokenS2(SourceName.S2)
    crossref = FakeCrossref()
    stats = await run_reference_search(
        db_session, clients=fake_clients(s2, crossref), cache=None, max_queries=10
    )
    assert stats.stop_reason is None  # a permanent error does not stop the run
    assert len(s2.queries) == 1 and crossref.queries == []  # S2 gave no answer -> no Crossref
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.search_status == ReferenceSearchStatus.PENDING
    assert edge.search_attempts == 1  # the attempt was counted


# --- budget caps and order ------------------------------------------------------------------


async def test_query_cap_and_order_newest_library_paper_first(
    db_session: AsyncSession,
) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    older = await make_citing(db_session, doi="10.5555/older")
    older.created_at = now - timedelta(days=10)
    newer = await make_citing(db_session, doi="10.5555/newer")
    newer.created_at = now
    await db_session.flush()
    await add_pending_edge(
        db_session,
        older,
        "Older paper reference. (2020).",
        raw_title="Older paper reference",
        raw_year=2020,
    )
    await add_pending_edge(
        db_session,
        newer,
        "Newer paper reference. (2021).",
        raw_title="Newer paper reference",
        raw_year=2021,
    )
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    s2.add_match(
        "Newer paper reference",
        s2_paper(
            "Newer paper reference",
            year=2021,
            author="New Author",
            s2_id="aa" * 20,
            doi="10.5555/newer-ref",
        ),
    )
    stats = await run_reference_search(
        db_session, clients=fake_clients(s2), cache=None, max_queries=1
    )
    assert stats.queries == 1
    assert stats.stop_reason == "budget"
    assert stats.linked_s2 == 1
    # the most recently added library paper was searched first; the older one is untouched
    assert s2.queries == ["Newer paper reference"]
    (newer_edge,) = await edges_of(db_session, newer.id)
    assert newer_edge.cited_id is not None and newer_edge.search_status is None
    assert newer_edge.search_attempts == 1
    (older_edge,) = await edges_of(db_session, older.id)
    assert older_edge.cited_id is None
    assert older_edge.search_status == ReferenceSearchStatus.PENDING
    assert older_edge.search_attempts == 0


async def test_time_budget_stops_the_run(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    clock = FakeClock()
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    stats = await run_reference_search(
        db_session,
        clients=fake_clients(s2),
        cache=None,
        now=clock,
        time_budget_s=0.0,  # deadline is now: the first query would already be past it
        max_queries=10,
    )
    assert stats.stop_reason == "budget"
    assert stats.queries == 0 and s2.queries == []
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.search_status == ReferenceSearchStatus.PENDING


async def test_lock_held_by_another_worker_returns_at_once(db_session: AsyncSession) -> None:
    import os

    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    url = os.environ["PAPERZ_DATABASE_URL"]
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execute(
                text("SELECT pg_advisory_lock(hashtext(:key))"), {"key": REFERENCE_SEARCH_LOCK_KEY}
            )
            stats = await run_reference_search(db_session, clients=fake_clients(), cache=None)
            assert stats.lock_held_elsewhere is True
            assert stats.edges == 0  # nothing was processed
            await conn.execute(
                text("SELECT pg_advisory_unlock(hashtext(:key))"),
                {"key": REFERENCE_SEARCH_LOCK_KEY},
            )
    finally:
        await engine.dispose()
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.search_status == ReferenceSearchStatus.PENDING
    # once released, a run proceeds
    stats = await run_reference_search(db_session, clients=fake_clients(), cache=None)
    assert stats.lock_held_elsewhere is False and stats.edges == 1


# --- attempt cap, no_match bookkeeping, cache -------------------------------------------------


async def test_attempt_cap_turns_poison_edge_into_no_match_without_query(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session,
        citing,
        f"{COLA_TITLE}. (2018).",
        raw_title=COLA_TITLE,
        raw_year=2018,
        attempts=MAX_SEARCH_ATTEMPTS,
    )
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=None)
    assert stats.no_match == 1 and stats.queries == 0 and s2.queries == []
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.search_status == ReferenceSearchStatus.NO_MATCH
    assert edge.search_attempts == MAX_SEARCH_ATTEMPTS
    assert edge.searched_at is not None


async def test_no_match_is_cached_and_attempts_counted(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    h = Harness()
    cache = h.cache
    s2 = FakeTitleMatchSourceClient(SourceName.S2)  # no canned match: None
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=cache)
    assert stats.no_match == 1 and len(s2.queries) == 1
    (edge,) = await edges_of(db_session, citing.id)
    assert edge.search_status == ReferenceSearchStatus.NO_MATCH
    assert edge.search_attempts == 1 and edge.searched_at is not None
    # the negative answer is in the refsearch cache
    from paperz.pipeline.reference_resolution import _search_cache_key

    assert await cache.get(_search_cache_key(SourceName.S2, COLA_TITLE)) is not None
    # a re-parse would reset the edge to pending; the next run serves the search from the cache
    edge.search_status = ReferenceSearchStatus.PENDING
    await db_session.flush()
    stats2 = await run_reference_search(db_session, clients=fake_clients(s2), cache=cache)
    assert stats2.no_match == 1
    assert len(s2.queries) == 1  # no new query: cache hit is free
    await db_session.refresh(edge)
    assert edge.search_attempts == 2
    await h.aclose()


async def test_search_cache_shared_between_two_edges_with_same_title(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE} again. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    h = Harness()
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    paper = s2_paper(
        COLA_TITLE,
        year=2018,
        author="Alex Warstadt",
        s2_id="c01a" * 10,
        doi="10.48550/arxiv.1805.12471",
    )
    s2.add_match(COLA_TITLE, paper)
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=h.cache)
    assert stats.linked_s2 == 1 and stats.merged_into_existing == 1
    assert len(s2.queries) == 1  # the second edge was served from the refsearch cache
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id is not None
    await h.aclose()


# --- merge and self-match rules ---------------------------------------------------------------


async def test_job_merges_into_existing_edge_and_self_match_is_no_match(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    library = Paper(title=COLA_TITLE, year=2018, doi="10.48550/arxiv.1805.12471", s2_id="c01a" * 10)
    db_session.add(library)
    await db_session.flush()
    existing = Citation(citing_id=citing.id, cited_id=library.id, sources=["s2"], contexts=[])
    db_session.add(existing)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    await db_session.flush()
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    s2.add_match(
        COLA_TITLE,
        s2_paper(
            COLA_TITLE,
            year=2018,
            author="Alex Warstadt",
            s2_id="c01a" * 10,
            doi="10.48550/arxiv.1805.12471",
        ),
    )
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=None)
    assert stats.merged_into_existing == 1
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].id == existing.id

    # a self-match gives no_match
    self_edge = await add_pending_edge(
        db_session, citing, "The citing paper. (2024).", raw_title="The citing paper", raw_year=2024
    )
    citing.title = "The citing paper"
    await db_session.flush()
    s2b = FakeTitleMatchSourceClient(SourceName.S2)
    # the candidate resolves to the citing paper itself (same DOI)
    s2b.add_match(
        "The citing paper",
        s2_paper(
            "The citing paper", year=2024, author="X", s2_id=f"{9:040x}", doi="10.5555/pr-citing"
        ),
    )
    stats2 = await run_reference_search(db_session, clients=fake_clients(s2b), cache=None)
    assert stats2.no_match == 1
    await db_session.refresh(self_edge)
    assert self_edge.cited_id is None and self_edge.search_status == ReferenceSearchStatus.NO_MATCH


# --- identifier stage runs first in the job -----------------------------------------------------


async def test_job_runs_identifier_stage_for_pending_edges_with_ids(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    edge = await add_pending_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
        raw_url=f"https://arxiv.org/abs/{ARXIV_ID}",
    )
    s2 = FakeSourceClient(SourceName.S2)  # not a TitleMatchSource: no title search at all
    s2.add(
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(arxiv_id=ARXIV_ID, s2_id="ab" * 20),
            title="A synthetic arXiv-linked reference about retrieval",
            year=2021,
        )
    )
    stats = await run_reference_search(
        db_session, clients=fake_clients(s2), cache=None, max_queries=0
    )
    assert (
        stats.linked_by_id == 1 and stats.queries == 0
    )  # the identifier stage is outside the budget
    await db_session.refresh(edge)
    assert edge.cited_id is not None and edge.search_status is None
    stub = await db_session.get(Paper, edge.cited_id)
    assert stub is not None and stub.arxiv_id == ARXIV_ID and stub.metadata_fetched_at is not None


# --- metadata fetch after linking + NULL->pending marking + order --------------------------------


async def test_metadata_fetched_for_papers_linked_by_the_run(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    paper = s2_paper(
        COLA_TITLE,
        year=2018,
        author="Alex Warstadt",
        s2_id="c01a" * 10,
        doi="10.48550/arxiv.1805.12471",
    )
    s2.add_match(COLA_TITLE, paper)
    s2.add(paper)  # the batch (get_papers) knows it too, for the metadata fetch
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=None)
    assert stats.linked_s2 == 1
    assert stats.metadata_fetched == 1
    edges = await edges_of(db_session, citing.id)
    stub = await db_session.get(Paper, edges[0].cited_id)
    assert stub is not None and stub.metadata_fetched_at is not None


async def test_metadata_fetch_source_unavailable_leaves_papers_for_backfill(
    db_session: AsyncSession,
) -> None:
    class UnavailableS2(FakeTitleMatchSourceClient):
        async def get_papers(self, identifiers: list[Any]) -> list[SourcePaper | None]:
            raise SourceUnavailable(SourceName.S2, 60.0)

    citing = await make_citing(db_session)
    await add_pending_edge(
        db_session, citing, f"{COLA_TITLE}. (2018).", raw_title=COLA_TITLE, raw_year=2018
    )
    s2 = UnavailableS2(SourceName.S2)
    s2.add_match(
        COLA_TITLE,
        s2_paper(
            COLA_TITLE,
            year=2018,
            author="Alex Warstadt",
            s2_id="c01a" * 10,
            doi="10.48550/arxiv.1805.12471",
        ),
    )
    citing_id = citing.id  # capture before the run (its rollback expires ORM objects)
    stats = await run_reference_search(db_session, clients=fake_clients(s2), cache=None)
    assert stats.linked_s2 == 1  # the title search itself worked (the fake answers it)
    assert stats.metadata_fetched == 0  # the post-link metadata fetch was unavailable
    edges = await edges_of(db_session, citing_id)
    cited_id = edges[0].cited_id
    stub = (await db_session.execute(select(Paper).where(Paper.id == cited_id))).scalar_one()
    assert stub.metadata_fetched_at is None  # left for the backfill


async def test_mark_library_raw_edges_pending(db_session: AsyncSession) -> None:
    library = await make_citing(db_session)
    reference = Paper(doi="10.5555/ref", title="A reference", in_library=False)
    db_session.add(reference)
    await db_session.flush()
    e1 = await add_pending_edge(db_session, library, "Title one. (2020).", raw_title="Title one")
    e1.search_status = None  # a pre-0023 raw edge
    e2 = await add_pending_edge(db_session, library, "Title two. (2020).", raw_title="Title two")
    e2.search_status = ReferenceSearchStatus.NO_MATCH
    linked = Citation(citing_id=library.id, cited_id=reference.id, sources=["s2"], contexts=[])
    db_session.add(linked)
    e3 = await add_pending_edge(
        db_session, reference, "Ref-side raw. (2020).", raw_title="Ref-side raw"
    )
    e3.search_status = None
    await db_session.flush()
    marked = await mark_library_raw_edges_pending(db_session)
    assert marked == 1
    await db_session.refresh(e1)
    assert e1.search_status == ReferenceSearchStatus.PENDING
    await db_session.refresh(e2)
    assert e2.search_status == ReferenceSearchStatus.NO_MATCH  # untouched
    await db_session.refresh(linked)
    assert linked.search_status is None  # linked edges stay NULL
    await db_session.refresh(e3)
    assert e3.search_status is None  # non-library citing paper: stays NULL
    # --paper restricts to one paper
    e1.search_status = None
    await db_session.flush()
    marked = await mark_library_raw_edges_pending(db_session, paper_id=library.id)
    assert marked == 1


async def test_select_pending_edges_order(db_session: AsyncSession) -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    older = await make_citing(db_session, doi="10.5555/older")
    older.created_at = now - timedelta(days=5)
    newer = await make_citing(db_session, doi="10.5555/newer")
    newer.created_at = now
    ref = Paper(doi="10.5555/ref2", title="Ref", in_library=False)
    db_session.add(ref)
    await db_session.flush()
    await add_pending_edge(db_session, older, "A. (2020).", raw_title="A")
    edge_b = await add_pending_edge(db_session, newer, "B. (2020).", raw_title="B")
    edge_b.created_at = now - timedelta(hours=1)
    edge_c = await add_pending_edge(db_session, newer, "C. (2020).", raw_title="C")
    edge_c.created_at = now
    await db_session.flush()
    await add_pending_edge(db_session, ref, "D. (2020).", raw_title="D")
    # a non-library citing paper's pending edge sorts after the library ones
    rows = await select_pending_edges(db_session)
    titles = [e.raw_title for e, _paper in rows]
    assert titles == ["B", "C", "A", "D"]
    papers = [p.title for _e, p in rows]
    assert papers == ["The citing paper", "The citing paper", "The citing paper", "Ref"]
