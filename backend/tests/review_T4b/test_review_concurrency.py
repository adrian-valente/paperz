"""Adversarial review tests (T4b): concurrent upserts of the same paper from two sessions.

The task requires upsert_paper to be safe when the API and the worker insert the same paper
concurrently — by DOI, by arXiv id, **and by title-only match**. These tests run on committed
data with their own engines (the ``db_session`` fixture rolls back) and clean up afterwards.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.settings import Settings
from paperz.models.papers import Author, Paper, PaperAlias
from paperz.models.users import User
from paperz.pipeline.upsert import upsert_paper


def make_source(**kwargs: object) -> SourcePaper:
    defaults = dict(
        source=SourceName.S2,
        ids=ExternalIds(),
        title="A Concurrent Review Paper",
        authors=[SourceAuthor(name="Con Curry")],
        year=2024,
        landing_url=None,
    )
    defaults.update(kwargs)
    return SourcePaper(**defaults)


@pytest.mark.db
async def test_concurrent_title_only_upsert_creates_single_row(settings: Settings) -> None:
    """Two sessions upsert the same paper with NO external ids (title-only match).

    Both run find_existing before either commits, so both see nothing and both insert.
    There is no unique column to serialize on at insert time, so the current implementation
    creates TWO rows for one paper. Expected: exactly one row (the loser must detect the
    winner and update/merge instead).
    """
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    sp = make_source(
        title=f"Title Only Concurrent {suffix}",
        authors=[SourceAuthor(name=f"Con Curry {suffix}")],
    )
    try:
        async with sessionmaker() as s1, sessionmaker() as s2:
            t1 = asyncio.create_task(upsert_paper(s1, sp))
            r1 = await asyncio.wait_for(t1, timeout=15)  # s1 inserted, not committed yet
            t2 = asyncio.create_task(upsert_paper(s2, sp))
            await asyncio.sleep(0.3)  # let s2 reach its citation-key insert (blocks on s1)
            await s1.commit()
            error: BaseException | None = None
            try:
                r2 = await asyncio.wait_for(t2, timeout=15)
            except BaseException as e:  # any crash of the losing session is a defect
                error = e
            await s2.commit()
        assert error is None, (
            f"the losing session crashed instead of resolving to the winner: {error!r}"
        )
        assert r1.paper.id == r2.paper.id
        async with sessionmaker() as s:
            count = (
                await s.execute(
                    select(func.count()).select_from(Paper).where(Paper.title == sp.title)
                )
            ).scalar_one()
            assert count == 1, f"concurrent title-only upserts created {count} rows for one paper"
    finally:
        async with sessionmaker() as s:
            await s.execute(delete(Paper).where(Paper.title == sp.title))
            await s.execute(delete(Author).where(Author.name == sp.authors[0].name))
            await s.commit()
        await engine.dispose()


@pytest.mark.db
async def test_race_loser_still_records_added_by_and_seed(settings: Settings) -> None:
    """The worker (no added_by) wins the insert race for a DOI; the API session (added_by,
    is_seed=True) loses it. Design §6.1: "Every ingested paper records added_by" and a pasted
    paper is a seed — the losing session's metadata must still land on the winning row.
    """
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    doi = f"10.9999/t4b-review-race-{suffix}"
    author_name = f"Race Loser {suffix}"
    email = f"reviewer-{suffix}@example.com"
    worker_source = make_source(
        ids=ExternalIds(doi=doi),
        title=f"Race Metadata {suffix}",
        authors=[SourceAuthor(name=author_name)],
    )
    api_source = make_source(
        ids=ExternalIds(doi=doi),
        title=f"Race Metadata {suffix}",
        authors=[SourceAuthor(name=author_name)],
    )
    try:
        async with sessionmaker() as s:
            user = User(email=email, password_hash="x", name=email)
            s.add(user)
            await s.commit()
            user_id = user.id
        async with sessionmaker() as s1, sessionmaker() as s2:
            t1 = asyncio.create_task(upsert_paper(s1, worker_source))
            r1 = await asyncio.wait_for(t1, timeout=15)  # worker inserted, uncommitted
            t2 = asyncio.create_task(
                upsert_paper(s2, api_source, added_by=user_id, is_seed=True, min_depth=0)
            )
            await asyncio.sleep(0.3)  # let s2 block on the conflicting DOI insert
            await s1.commit()
            r2 = await asyncio.wait_for(t2, timeout=15)
            await s2.commit()
        assert r1.paper.id == r2.paper.id  # one row, both resolved to it
        assert r1.created != r2.created
        async with sessionmaker() as s:
            paper = (await s.execute(select(Paper).where(Paper.doi == doi))).scalar_one()
            assert paper.added_by == user_id, "the losing API session's added_by was dropped"
            assert paper.is_seed is True, "the losing API session's is_seed flag was dropped"
    finally:
        async with sessionmaker() as s:
            await s.execute(delete(PaperAlias).where(PaperAlias.value == doi))
            await s.execute(delete(Paper).where(Paper.doi == doi))
            await s.execute(delete(Author).where(Author.name == author_name))
            await s.execute(delete(User).where(User.email == email))
            await s.commit()
        await engine.dispose()


@pytest.mark.db
async def test_concurrent_citation_key_collision_retries_with_suffix(settings: Settings) -> None:
    """Two papers with the same base citation key assigned concurrently: the loser's
    savepoint insert hits ``uq_papers_citation_key`` and the retry loop must recover with
    the next suffix (e.g. ``...a``) — not crash and not poison the transaction.
    """
    from paperz.models.papers import PaperAuthor
    from paperz.pipeline.citation_keys import ensure_citation_key

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    title = f"Key Collision {suffix}"
    author_name = f"Key Author {suffix}"
    try:
        async with sessionmaker() as s:
            author = Author(name=author_name)
            s.add(author)
            await s.commit()
            author_id = author.id
        async with sessionmaker() as s1, sessionmaker() as s2:
            p1 = Paper(title=title, year=2024)
            s1.add(p1)
            await s1.flush()
            s1.add(PaperAuthor(paper_id=p1.id, author_id=author_id, position=0))
            await s1.flush()
            k1 = await asyncio.wait_for(asyncio.create_task(ensure_citation_key(s1, p1)), 15)

            p2 = Paper(title=title, year=2024)
            s2.add(p2)
            await s2.flush()
            s2.add(PaperAuthor(paper_id=p2.id, author_id=author_id, position=0))
            await s2.flush()
            t2 = asyncio.create_task(ensure_citation_key(s2, p2))
            await asyncio.sleep(0.3)  # let s2 block on s1's uncommitted key
            await s1.commit()
            k2 = await asyncio.wait_for(t2, 15)  # must retry with the "a" suffix, not crash
            await s2.commit()
        assert (
            k1 is not None and k2 is not None
        )  # full metadata: R7's ensure_citation_key returns str | None
        assert k1 != k2
        assert k2 == k1 + "a"
    finally:
        async with sessionmaker() as s:
            await s.execute(delete(Paper).where(Paper.title == title))
            await s.execute(delete(Author).where(Author.name == author_name))
            await s.commit()
        await engine.dispose()
