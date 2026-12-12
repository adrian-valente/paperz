"""Tests for the reference-metadata backfill devtool
(``paperz.devtools.backfill_reference_metadata``), with respx on synthetic S2 responses.

The devtool runs the ``references`` step's fetch (:func:`fetch_papers_metadata`) over every
out-of-library paper with ``metadata_fetched_at IS NULL``, in batches, committing per batch; the
dry run rolls every batch back but reports the actual changes. The devtool builds its own
Postgres-backed source repos from the given sessionmaker, so the tests use a real engine
(committed rows, tracked and deleted again afterwards — the ``committed_db`` pattern), not the
single-connection ``db_sm`` fixture.
"""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
import respx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import SourceClient
from paperz.core.settings import Settings
from paperz.devtools.backfill_reference_metadata import format_report, run
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.sources.crossref import CrossrefClient
from paperz.sources.pubmed import PubMedClient
from paperz.sources.semantic_scholar import SemanticScholarClient
from tests.fixture_support import Harness
from tests.test_steps_references import S2_BATCH_URL, _s2_entry


def _clients(h: Harness) -> dict[SourceName, SourceClient]:
    return {
        SourceName.S2: SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache),
        SourceName.PUBMED: PubMedClient(h.source_http(SourceName.PUBMED)),
        SourceName.CROSSREF: CrossrefClient(h.source_http(SourceName.CROSSREF)),
    }


pytestmark = pytest.mark.db


@pytest.fixture
async def real_sm(settings: Settings) -> Any:
    """A sessionmaker on a real engine; created papers (and the authors the upserts created
    for them) are deleted again after the test."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    created: list[UUID] = []
    # Start from a clean candidate set: earlier committed runs may have left unfetched references.
    async with sm() as session, session.begin():
        await session.execute(
            delete(Paper).where(Paper.in_library.is_(False), Paper.metadata_fetched_at.is_(None))
        )
        existing_author_ids = set((await session.execute(select(Author.id))).scalars().all())
    try:
        yield sm, created
    finally:
        async with sm() as session, session.begin():
            if created:
                await session.execute(delete(Paper).where(Paper.id.in_(created)))
            # The upserts also created ``authors`` rows; remove the ones this test added (any
            # author still linked to a paper is left alone).
            await session.execute(
                delete(Author).where(
                    Author.id.not_in(existing_author_ids),
                    ~Author.id.in_(select(PaperAuthor.author_id)),
                )
            )
        await engine.dispose()


async def _seed_papers(
    sm: async_sessionmaker[AsyncSession], created: list[UUID]
) -> dict[str, UUID]:
    async with sm() as session, session.begin():
        ids: dict[str, UUID] = {}
        for key, kwargs in {
            "a": {"title": "ref a", "doi": "10.5555/bf-a", "status": "unprocessed"},
            "b": {"title": "ref b", "doi": "10.5555/bf-b", "status": "unprocessed"},
            "library": {"title": "library", "doi": "10.5555/bf-lib", "in_library": True},
            "done": {
                "title": "already fetched",
                "doi": "10.5555/bf-done",
                "status": "unprocessed",
                "metadata_fetched_at": datetime(2026, 1, 1, tzinfo=UTC),
            },
        }.items():
            paper = Paper(**kwargs)  # type: ignore[arg-type]
            session.add(paper)
            await session.flush()
            ids[key] = paper.id
            created.append(paper.id)
    return ids


def _mock_s2(router: Any) -> None:
    def batch(request: httpx.Request) -> httpx.Response:
        ids = json.loads(request.content)["ids"]
        entries = {
            "DOI:10.5555/bf-a": _s2_entry(
                "a" * 40, "10.5555/bf-a", title="Backfill A", abstract="abs a"
            ),
            "DOI:10.5555/bf-b": _s2_entry(
                "b" * 40, "10.5555/bf-b", title="Backfill B", abstract="abs b"
            ),
        }
        return httpx.Response(200, json=[entries.get(i) for i in ids])

    router.post(S2_BATCH_URL).mock(side_effect=batch)
    # The PubMed/Crossref fallbacks have nothing to fetch here (no PMIDs; Crossref 404s).
    router.get(url__regex=r"https://api\.crossref\.org/.*").mock(
        return_value=httpx.Response(404, json={"message": "not found"})
    )
    router.get(url__regex=r"https://eutils\.ncbi\.nlm\.nih\.gov/.*").mock(
        return_value=httpx.Response(404, json={})
    )


async def test_dry_run_reports_without_writing(real_sm: Any) -> None:
    sm, created = real_sm
    ids = await _seed_papers(sm, created)
    h = Harness()
    with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
        _mock_s2(router)
        report = await run(sm, apply=False, clients=_clients(h))
    await h.aclose()
    assert report.applied is False
    assert report.stats.candidates == 2  # only the two references without metadata_fetched_at
    assert report.stats.fetched == 2
    assert report.stats.abstracts_filled == 2
    assert "DRY RUN" in format_report(report)
    async with sm() as session:
        for key in ("a", "b"):
            paper = await session.get(Paper, ids[key])
            assert paper is not None
            assert paper.metadata_fetched_at is None  # rolled back
            assert paper.title == f"ref {key}"


async def test_apply_commits_per_batch_and_reports(real_sm: Any) -> None:
    sm, created = real_sm
    ids = await _seed_papers(sm, created)
    h = Harness()
    with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
        _mock_s2(router)
        report = await run(sm, apply=True, limit=1, clients=_clients(h))
    await h.aclose()
    assert report.applied is True
    assert report.stats.candidates == 1  # --limit 1
    assert report.batches == 1
    assert "APPLY" in format_report(report)
    async with sm() as session:
        # --limit 1 fetches exactly one of the two candidates (candidates are ordered by id,
        # so which one is not deterministic); the other is beyond the limit.
        fetched = [
            key
            for key in ("a", "b")
            if (await session.get(Paper, ids[key])).metadata_fetched_at is not None
        ]
        assert len(fetched) == 1
        paper = await session.get(Paper, ids[fetched[0]])
        assert paper.abstract == f"abs {fetched[0]}"
        other_key = "b" if fetched[0] == "a" else "a"
        other = await session.get(Paper, ids[other_key])
        assert other is not None and other.metadata_fetched_at is None  # beyond the limit
        library = await session.get(Paper, ids["library"])
        assert (
            library is not None and library.metadata_fetched_at is None
        )  # in the library: never a candidate
        done = await session.get(Paper, ids["done"])
        assert done is not None and done.metadata_fetched_at == datetime(2026, 1, 1, tzinfo=UTC)


async def test_second_apply_changes_nothing(real_sm: Any) -> None:
    sm, created = real_sm
    await _seed_papers(sm, created)
    h = Harness()
    with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
        _mock_s2(router)
        first = await run(sm, apply=True, clients=_clients(h))
        second = await run(sm, apply=True, clients=_clients(h))
    await h.aclose()
    assert first.stats.candidates == 2
    assert second.stats.candidates == 0  # everything already fetched
