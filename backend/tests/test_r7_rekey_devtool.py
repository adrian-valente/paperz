"""R7 tests for the ``paperz.devtools.rekey_citations`` devtool on a seeded test database:
dry run changes nothing, apply recomputes placeholder keys (and clears keys of metadata-less
papers), rewrites ``[@old]`` -> ``[@new]`` in current review pages and their revisions, and is
idempotent."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import LabelCreatedBy, ReviewAuthor, ReviewTrigger
from paperz.core.settings import Settings
from paperz.devtools.rekey_citations import format_report, rekey
from paperz.models.labels import Label, LabelPool
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.models.reviews import ReviewPage, ReviewPageRevision

pytestmark = pytest.mark.db


async def _add_paper(
    session: AsyncSession,
    *,
    title: str | None,
    year: int | None,
    author: str | None,
    citation_key: str | None,
    arxiv_id: str,
) -> Paper:
    paper = Paper(title=title, year=year, citation_key=citation_key, arxiv_id=arxiv_id)
    session.add(paper)
    await session.flush()
    if author is not None:
        row = Author(name=author)
        session.add(row)
        await session.flush()
        session.add(PaperAuthor(paper_id=paper.id, author_id=row.id, position=0))
        await session.flush()
    return paper


async def _seed(session: AsyncSession) -> dict[str, Paper]:
    """One paper per case: placeholder with full metadata now, untitled stub with a
    placeholder, a real key, and a title-only key that is already the best its metadata allows."""
    papers = {
        "renamed": await _add_paper(
            session,
            title="Clipstral",
            year=2025,
            author="Ada Lovelace",
            citation_key="anonndpaperbe",
            arxiv_id="2501.00001",
        ),
        "cleared": await _add_paper(
            session,
            title=None,
            year=None,
            author=None,
            citation_key="anonndpaperbl",
            arxiv_id="2501.00002",
        ),
        "real": await _add_paper(
            session,
            title="Graph Stuff",
            year=2024,
            author="Alice Smith",
            citation_key="smith2024graph",
            arxiv_id="2501.00003",
        ),
        "same": await _add_paper(
            session,
            title="Solo",
            year=None,
            author=None,
            citation_key="anonndsolo",
            arxiv_id="2501.00004",
        ),
    }
    pool = LabelPool(name=f"R7 pool {uuid.uuid4().hex[:8]}")
    session.add(pool)
    await session.flush()
    label = Label(pool_id=pool.id, name="R7 label", created_by=LabelCreatedBy.USER)
    session.add(label)
    await session.flush()
    session.add(
        ReviewPage(
            label_id=label.id,
            content_md="See [@anonndpaperbe] and [@anonndpaperbl; @smith2024graph].",
        )
    )
    session.add(
        ReviewPageRevision(
            label_id=label.id,
            content_md="As [@anonndpaperbe, p. 3] said.",
            author=ReviewAuthor.USER,
            trigger=ReviewTrigger.MANUAL,
        )
    )
    await session.flush()
    return papers


async def _keys(session: AsyncSession) -> dict[str, str | None]:
    rows = (await session.execute(select(Paper.arxiv_id, Paper.citation_key))).all()
    return {str(arxiv): key for arxiv, key in rows}


@pytest.mark.db
async def test_rekey_dry_run_writes_nothing(db_session: AsyncSession) -> None:
    papers = await _seed(db_session)
    before = await _keys(db_session)

    report = await rekey(db_session, apply=False)

    assert report.scanned == 4
    # renamed and cleared; "real" never changes, and "same" is already the best key its
    # metadata allows (title only), so neither counts as a placeholder
    assert report.placeholders == 2
    assert report.renamed == 1
    assert report.cleared == 1
    assert report.review_rows_rewritten == 0
    assert report.applied is False
    assert await _keys(db_session) == before  # nothing written
    page = (await db_session.execute(select(ReviewPage).limit(1))).scalars().first()
    assert page is not None
    assert page.content_md == "See [@anonndpaperbe] and [@anonndpaperbl; @smith2024graph]."
    assert "anonndpaperbe -> lovelace2025clipstral" in "\n".join(report.samples)
    assert "dry run" in format_report(report)
    assert papers["renamed"].citation_key == "anonndpaperbe"


@pytest.mark.db
async def test_rekey_apply_recomputes_clears_and_rewrites_reviews(db_session: AsyncSession) -> None:
    papers = await _seed(db_session)

    report = await rekey(db_session, apply=True)

    assert report.renamed == 1
    assert report.cleared == 1
    assert report.review_rows_rewritten == 2  # the page and the revision (distinct rows)
    keys = await _keys(db_session)
    assert keys == {
        "2501.00001": "lovelace2025clipstral",  # placeholder -> real key
        "2501.00002": None,  # no title and no author -> NULL
        "2501.00003": "smith2024graph",  # real key never changes
        "2501.00004": "anonndsolo",  # recomputes to itself (still no year/author)
    }
    assert papers["real"].citation_key == "smith2024graph"
    page = (await db_session.execute(select(ReviewPage))).scalars().one()
    revision = (await db_session.execute(select(ReviewPageRevision))).scalars().one()
    assert page.content_md == "See [@lovelace2025clipstral] and [@smith2024graph]."
    assert revision.content_md == "As [@lovelace2025clipstral, p. 3] said."


@pytest.mark.db
async def test_rekey_apply_is_idempotent(db_session: AsyncSession) -> None:
    await _seed(db_session)
    first = await rekey(db_session, apply=True)
    assert first.renamed == 1 and first.cleared == 1

    second = await rekey(db_session, apply=True)
    assert second.scanned == 3  # the cleared paper no longer has a key
    assert second.renamed == 0
    assert second.cleared == 0
    assert second.review_rows_rewritten == 0
    assert await _keys(db_session) == {
        "2501.00001": "lovelace2025clipstral",
        "2501.00002": None,
        "2501.00003": "smith2024graph",
        "2501.00004": "anonndsolo",
    }


@pytest.mark.db
def test_rekey_cli_dry_run_runs_against_a_database(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    """The module entrypoint (``python -m paperz.devtools.rekey_citations --dry-run``) works and
    writes nothing (the seeded rows of other tests are in their own uncommitted transaction, so
    this connection sees an empty library and reports zero)."""
    from paperz.devtools.rekey_citations import main

    exit_code = main(["--dry-run", "--db-url", settings.database_url])
    assert exit_code == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "dry run: nothing was written" in out
