"""R7 tests for ``paperz.pipeline.citation_keys``: no placeholder key at add time (NULL while a
paper has neither title nor first author), recomputation of placeholder keys once metadata
lands, and the ``[@old]`` -> ``[@new]`` rewrite of review pages on a rename."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import LabelCreatedBy, ReviewAuthor, ReviewTrigger
from paperz.models.labels import Label, LabelPool
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.pipeline.citation_keys import (
    ensure_citation_key,
    is_placeholder_key,
    keyable_metadata,
    rewrite_review_citations,
)
from paperz.reviews.citations import rename_citation_key


@pytest.mark.parametrize(
    ("title", "first_author", "expected"),
    [
        (None, None, False),
        ("", "", False),
        ("   ", "   ", False),
        ("Clipstral", None, True),
        (None, "Ada Lovelace", True),
        ("Clipstral", "Ada Lovelace", True),
    ],
)
def test_keyable_metadata(title: str | None, first_author: str | None, expected: bool) -> None:
    assert keyable_metadata(title, first_author) is expected


@pytest.mark.parametrize(
    ("key", "title", "first_author", "year", "expected"),
    [
        # built while author, year and title were all missing (the old add-time placeholder):
        # still the best key while nothing is known (ensure_citation_key clears it to NULL)...
        ("anonndpaperbl", None, None, None, False),
        # ...and rebuilt as soon as a title or an author arrives
        ("anonndpaperbl", "Clipstral", None, None, True),
        # built while the year was missing
        ("lovelacendclipstral", "Clipstral", "Ada Lovelace", 2025, True),
        # built while the author was missing
        ("anon2025clipstral", "Clipstral", "Ada Lovelace", 2025, True),
        # built while the title was missing
        ("lovelace2025paper", "Clipstral", "Ada Lovelace", 2025, True),
        # built from complete metadata: real key, with or without a collision suffix
        ("lovelace2025clipstral", "Clipstral", "Ada Lovelace", 2025, False),
        ("lovelace2025clipstrala", "Clipstral", "Ada Lovelace", 2025, False),
        # a title whose first significant word really is "paper": the substitution coincides
        # with the real word, so the key is not treated as a placeholder
        ("lovelace2025paper", "Paper Planes", "Ada Lovelace", 2025, False),
        # a key built from complete metadata never changes, even when the metadata changes
        ("lovelace2025clipstral", "Embeddings for everything", "Ada Lovelace", 2025, False),
        ("lovelace2025clipstral", "Clipstral", "Ada Lovelace", 2026, False),
        ("lovelace2025clipstral", "Clipstral", "Grace Hopper", 2025, False),
        ("lovelace2025clipstral", "Clipstral", "Ada Lovelace", None, False),
        ("lovelace2025clipstral", None, "Ada Lovelace", 2025, False),
        ("lovelace2025clipstral", "Clipstral", None, 2025, False),
        # a paper that will never have a year keeps its key and its suffix
        ("lovelacendclipstral", "Clipstral", "Ada Lovelace", None, False),
        ("lovelacendclipstralb", "Clipstral", "Ada Lovelace", None, False),
    ],
)
def test_is_placeholder_key(
    key: str, title: str | None, first_author: str | None, year: int | None, expected: bool
) -> None:
    assert is_placeholder_key(key, title, first_author, year) is expected


@pytest.mark.parametrize(
    ("content", "old", "new", "expected"),
    [
        ("See [@old].", "old", "new", "See [@new]."),
        ("See [@old; @other].", "old", "new", "See [@new; @other]."),
        ("See [@old, p. 3].", "old", "new", "See [@new, p. 3]."),
        ("See [@other; @old, p. 3].", "old", "new", "See [@other; @new, p. 3]."),
        # removal (new is None)
        ("See [@old].", "old", None, "See ."),
        ("See [@old; @other].", "old", None, "See [@other]."),
        ("See [@old, p. 3; @other].", "old", None, "See [@other]."),
        # keys that merely contain the old key as a prefix are untouched
        ("See [@older] and [@old].", "old", "new", "See [@older] and [@new]."),
        ("Nothing here.", "old", "new", "Nothing here."),
        ("The word old alone.", "old", "new", "The word old alone."),
    ],
)
def test_rename_citation_key(content: str, old: str, new: str | None, expected: str) -> None:
    assert rename_citation_key(content, old, new) == expected


async def _paper_with_author(
    session: AsyncSession, *, title: str | None, year: int | None, author: str | None
) -> Paper:
    paper = Paper(title=title, year=year)
    session.add(paper)
    await session.flush()
    if author is not None:
        row = Author(name=author)
        session.add(row)
        await session.flush()
        session.add(PaperAuthor(paper_id=paper.id, author_id=row.id, position=0))
        await session.flush()
    return paper


async def _review_rows(
    session: AsyncSession, content_md: str, pool_name: str | None = None
) -> tuple[ReviewPage, ReviewPageRevision]:
    pool = LabelPool(name=pool_name or f"R7 pool {uuid.uuid4().hex[:8]}")
    session.add(pool)
    await session.flush()
    label = Label(pool_id=pool.id, name="R7 label", created_by=LabelCreatedBy.USER)
    session.add(label)
    await session.flush()
    page = ReviewPage(label_id=label.id, content_md=content_md)
    revision = ReviewPageRevision(
        label_id=label.id,
        content_md=content_md,
        author=ReviewAuthor.USER,
        trigger=ReviewTrigger.MANUAL,
    )
    session.add_all([page, revision])
    await session.flush()
    return page, revision


@pytest.mark.db
async def test_ensure_citation_key_none_without_metadata(db_session: AsyncSession) -> None:
    """The add-by-identifier path: no title, no author -> NULL key, no index write."""
    paper = Paper(arxiv_id="2612.04257")
    db_session.add(paper)
    await db_session.flush()
    assert await ensure_citation_key(db_session, paper) is None
    assert paper.citation_key is None


@pytest.mark.db
async def test_ensure_citation_key_assigns_placeholder_for_title_only(
    db_session: AsyncSession,
) -> None:
    """A title (or an author) alone already allows a key — built while year/author are missing:
    kept while the metadata stays the same, rebuilt once an author or a year arrives."""
    paper = await _paper_with_author(db_session, title="Clipstral", year=None, author=None)
    key = await ensure_citation_key(db_session, paper)
    assert key == "anonndclipstral"
    assert not is_placeholder_key(key, paper.title, None, paper.year)
    assert is_placeholder_key(key, paper.title, "Ada Lovelace", 2025)


@pytest.mark.db
async def test_ensure_citation_key_recomputes_placeholder_and_rewrites_reviews(
    db_session: AsyncSession,
) -> None:
    paper = await _paper_with_author(db_session, title="Clipstral", year=None, author=None)
    assert await ensure_citation_key(db_session, paper) == "anonndclipstral"
    page, revision = await _review_rows(
        db_session, "See [@anonndclipstral] and [@anonndclipstral, p. 3; @other]."
    )

    # Metadata lands (resolve / upsert fills year and the first author).
    paper.year = 2025
    author = Author(name="Ada Lovelace")
    db_session.add(author)
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=0))
    await db_session.flush()

    key = await ensure_citation_key(db_session, paper)
    assert key == "lovelace2025clipstral"
    assert paper.citation_key == key
    # The real key is stable: asking again (or after more fills) never changes it.
    assert await ensure_citation_key(db_session, paper) == key
    # The review page and its revision now cite the new key, locators and other keys kept.
    expected_md = "See [@lovelace2025clipstral] and [@lovelace2025clipstral, p. 3; @other]."
    assert page.content_md == expected_md
    assert revision.content_md == expected_md


@pytest.mark.db
async def test_ensure_citation_key_keeps_real_key(db_session: AsyncSession) -> None:
    paper = await _paper_with_author(
        db_session, title="Graph Stuff", year=2024, author="Alice Smith"
    )
    assert await ensure_citation_key(db_session, paper) == "smith2024graph"
    # More metadata arriving (abstract, venue) must not change a key built from complete metadata.
    paper.abstract = "New abstract."
    await db_session.flush()
    assert await ensure_citation_key(db_session, paper) == "smith2024graph"


@pytest.mark.db
async def test_rewrite_review_citations_rewrites_pages_and_revisions(
    db_session: AsyncSession,
) -> None:
    page, revision = await _review_rows(db_session, "Cites [@oldkey] here.")
    other_page, _ = await _review_rows(db_session, "Cites [@otherkey] only.")
    rewritten = await rewrite_review_citations(db_session, "oldkey", "newkey")
    assert rewritten == {("review_pages", page.label_id), ("review_page_revisions", revision.id)}
    assert page.content_md == "Cites [@newkey] here."
    assert revision.content_md == "Cites [@newkey] here."
    assert other_page.content_md == "Cites [@otherkey] only."
    # Removal form: the citation disappears, the rest of the group survives.
    page.content_md = "See [@oldkey; @otherkey]."
    await db_session.flush()
    rewritten = await rewrite_review_citations(db_session, "oldkey", None)
    assert rewritten == {("review_pages", page.label_id)}
    assert page.content_md == "See [@otherkey]."


@pytest.mark.db
async def test_ensure_citation_key_suffixes_real_keys(db_session: AsyncSession) -> None:
    """The savepoint + next-suffix logic is kept for real keys."""
    first = await _paper_with_author(
        db_session, title="Graph Stuff", year=2024, author="Alice Smith"
    )
    second = await _paper_with_author(
        db_session, title="Graph Stuff Revisited", year=2024, author="Alice Smith"
    )
    assert await ensure_citation_key(db_session, first) == "smith2024graph"
    assert await ensure_citation_key(db_session, second) == "smith2024grapha"
    keys = dict((await db_session.execute(select(Paper.id, Paper.citation_key))).all())
    assert keys == {first.id: "smith2024graph", second.id: "smith2024grapha"}
