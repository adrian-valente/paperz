"""Adversarial review tests (T4b): paper_authors positions after merge.

``paper_authors(paper_id, author_id, position)`` is the ordered author list; position 0 is
the first author (used for the citation key and the fuzzy-match surname). When both papers
contribute authors, the moved rows must not collide with keep's existing positions —
otherwise ``ORDER BY position`` is ambiguous and ``position = 0`` is no longer unique
(``ensure_citation_key`` reads it with ``scalar_one_or_none``).
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.pipeline.citation_keys import ensure_citation_key
from paperz.pipeline.upsert import merge_papers


@pytest.mark.db
async def test_merge_does_not_create_duplicate_positions(db_session: AsyncSession) -> None:
    keep = Paper(title="Keep paper")
    drop = Paper(title="Drop paper")
    db_session.add_all([keep, drop])
    await db_session.flush()
    author_a = Author(name="Alice Smith")
    author_b = Author(name="Bob Jones")
    author_c = Author(name="Carol Doe")
    db_session.add_all([author_a, author_b, author_c])
    await db_session.flush()
    # keep: A@0 ; drop: B@0, C@1  (B and C are new for keep and move over with their positions)
    db_session.add(PaperAuthor(paper_id=keep.id, author_id=author_a.id, position=0))
    db_session.add(PaperAuthor(paper_id=drop.id, author_id=author_b.id, position=0))
    db_session.add(PaperAuthor(paper_id=drop.id, author_id=author_c.id, position=1))
    await db_session.flush()

    await merge_papers(db_session, keep=keep.id, drop=drop.id)

    positions = (
        (
            await db_session.execute(
                select(PaperAuthor.position)
                .where(PaperAuthor.paper_id == keep.id)
                .order_by(PaperAuthor.position)
            )
        )
        .scalars()
        .all()
    )
    # Three authors, three distinct positions 0,1,2 — no collision with keep's A@0.
    assert list(positions) == [0, 1, 2]


@pytest.mark.db
async def test_ensure_citation_key_works_after_author_merge(db_session: AsyncSession) -> None:
    """keep has no citation key yet; after merging in drop's authors (B@0) there must still
    be exactly one position-0 author, otherwise ensure_citation_key crashes."""
    keep = Paper(title="Keep paper", year=2024)
    drop = Paper(title="Drop paper", year=2024)
    db_session.add_all([keep, drop])
    await db_session.flush()
    author_a = Author(name="Alice Smith")
    author_b = Author(name="Bob Jones")
    db_session.add_all([author_a, author_b])
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=keep.id, author_id=author_a.id, position=0))
    db_session.add(PaperAuthor(paper_id=drop.id, author_id=author_b.id, position=0))
    await db_session.flush()

    merged = await merge_papers(db_session, keep=keep.id, drop=drop.id)
    key = await ensure_citation_key(db_session, merged)  # must not raise MultipleResultsFound
    assert key == "smith2024keep"
