"""T42 tests for ``paperz.devtools.rederive_refs``: the dry-run/apply script that recomputes the
raw-reference fields of existing citations with the sprint-4 rules (drops stored GROBID table
fragments, moves author-list ``raw_title``s to ``raw_authors``, backfills NULL ``raw_*`` fields
from ``raw_reference``). Runs on the test database through :func:`rederive`; never touches the
network.
"""

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.devtools.rederive_refs import format_report, rederive
from paperz.models.papers import Citation, Paper

pytestmark = pytest.mark.db


async def make_citing(session: AsyncSession, tag: str) -> Paper:
    paper = Paper(doi=f"10.5555/t42-rd-{tag}", title=f"Citing {tag}", year=2024)
    session.add(paper)
    await session.flush()
    return paper


async def add_raw(
    session: AsyncSession,
    citing: Paper,
    raw: str,
    *,
    cited_id: uuid.UUID | None = None,
    raw_title: str | None = None,
    raw_year: int | None = None,
    raw_authors: str | None = None,
    raw_url: str | None = None,
) -> Citation:
    edge = Citation(
        citing_id=citing.id,
        cited_id=cited_id,
        raw_reference=raw,
        sources=["s2"],
        contexts=[],
        raw_title=raw_title,
        raw_year=raw_year,
        raw_authors=raw_authors,
        raw_url=raw_url,
    )
    session.add(edge)
    await session.flush()
    return edge


async def raw_edges(session: AsyncSession) -> list[Citation]:
    return list(
        (await session.execute(select(Citation).order_by(Citation.created_at, Citation.id)))
        .scalars()
        .all()
    )


async def test_dry_run_reports_but_writes_nothing(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session, "dry")
    await add_raw(db_session, citing, "0.82 0.79 91.2")
    await add_raw(
        db_session,
        citing,
        "Bradley Efron, Robert J Tibshirani (1993)",
        raw_title="Bradley Efron, Robert J Tibshirani",
        raw_year=1993,
    )
    await add_raw(
        db_session,
        citing,
        "Alex Warstadt, Shijie Wu. Corpus of linguistic acceptability. (2018). arXiv",
    )
    resolved_target = await make_citing(db_session, "target")
    await add_raw(
        db_session, citing, "Some resolved reference. (2020).", cited_id=resolved_target.id
    )

    report = await rederive(db_session, apply=False)
    assert report.applied is False
    # scanned counts only raw (cited_id IS NULL) rows; the resolved edge is not scanned
    assert report.scanned == 3
    assert report.table_fragments == 1
    assert report.author_list_titles == 1
    assert report.filled_title == 1 and report.filled_year == 1 and report.filled_authors == 1
    out = format_report(report)
    assert "DRY RUN" in out and "table fragments to drop:      1" in out
    assert "(dry run: nothing was written" in out
    assert report.samples  # a sample is printed

    # nothing was written
    edges = await raw_edges(db_session)
    assert len(edges) == 4
    by_raw = {e.raw_reference: e for e in edges}
    assert by_raw["0.82 0.79 91.2"].raw_title is None  # fragment still there
    assert by_raw["Bradley Efron, Robert J Tibshirani (1993)"].raw_title == (
        "Bradley Efron, Robert J Tibshirani"
    )
    assert (
        by_raw[
            "Alex Warstadt, Shijie Wu. Corpus of linguistic acceptability. (2018). arXiv"
        ].raw_title
        is None
    )


async def test_apply_drops_fragments_fixes_author_lists_and_backfills(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session, "apply")
    await add_raw(db_session, citing, "0.82 0.79 91.2")
    await add_raw(
        db_session,
        citing,
        "Bradley Efron, Robert J Tibshirani (1993)",
        raw_title="Bradley Efron, Robert J Tibshirani",
        raw_year=1993,
    )
    await add_raw(
        db_session,
        citing,
        "Alex Warstadt, Shijie Wu. Corpus of linguistic acceptability. (2018). arXiv",
    )
    resolved_target = await make_citing(db_session, "target2")
    await add_raw(
        db_session,
        citing,
        "Some resolved reference. (2020).",
        cited_id=resolved_target.id,
        raw_title="Some resolved reference",
    )

    report = await rederive(db_session, apply=True)
    assert report.applied is True
    assert report.table_fragments == 1 and report.author_list_titles == 1
    assert report.filled_title == 1 and report.filled_year == 1 and report.filled_authors == 1
    assert "APPLY" in format_report(report)

    edges = await raw_edges(db_session)
    by_raw = {e.raw_reference: e for e in edges}
    # the table fragment is gone
    assert "0.82 0.79 91.2" not in by_raw
    # the author list is no longer the title; the names are the authors
    al = by_raw["Bradley Efron, Robert J Tibshirani (1993)"]
    assert al.raw_title is None
    assert al.raw_authors == "B. Efron, R. J. Tibshirani"
    assert al.raw_year == 1993
    # NULL fields backfilled from the raw string
    bf = by_raw["Alex Warstadt, Shijie Wu. Corpus of linguistic acceptability. (2018). arXiv"]
    assert bf.raw_title == "Corpus of linguistic acceptability"
    assert bf.raw_year == 2018
    assert bf.raw_authors == "A. Warstadt"
    # the resolved edge is untouched
    assert by_raw["Some resolved reference. (2020)."].raw_title == "Some resolved reference"
    assert by_raw["Some resolved reference. (2020)."].cited_id == resolved_target.id


async def test_paper_scope_restricts_the_pass(db_session: AsyncSession) -> None:
    citing_a = await make_citing(db_session, "a")
    citing_b = await make_citing(db_session, "b")
    await add_raw(db_session, citing_a, "0.82 0.79 91.2")
    await add_raw(db_session, citing_b, "1 2.31 0.05 <0.001 ns")

    report = await rederive(db_session, apply=False, paper_id=citing_a.id)
    assert report.scanned == 1
    assert report.table_fragments == 1

    report_b = await rederive(db_session, apply=True, paper_id=citing_b.id)
    assert report_b.scanned == 1 and report_b.table_fragments == 1
    edges = await raw_edges(db_session)
    # only citing_b's fragment was deleted
    assert [e.citing_id for e in edges] == [citing_a.id]


async def test_author_list_title_with_existing_authors_keeps_them(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session, "keepauth")
    edge = await add_raw(
        db_session,
        citing,
        "Bradley Efron, Robert J Tibshirani (1993)",
        raw_title="Bradley Efron, Robert J Tibshirani",
        raw_authors="B. Efron et al.",
        raw_year=1993,
    )
    report = await rederive(db_session, apply=True)
    assert report.author_list_titles == 1
    await db_session.refresh(edge)
    assert edge.raw_title is None
    assert edge.raw_authors == "B. Efron et al."  # existing authors are not overwritten


async def test_table_fragment_with_a_year_is_not_dropped(db_session: AsyncSession) -> None:
    """A stored row that looks numeric but carries a year (or authors/URL) is a real reference
    for the dry run: only identity-less table rows are dropped."""
    citing = await make_citing(db_session, "fragyear")
    await add_raw(db_session, citing, "0.82 0.79 91.2 2019", raw_year=2019)
    await add_raw(db_session, citing, "0.82 0.79 91.2", raw_url="https://doi.org/10.1/x")
    report = await rederive(db_session, apply=True)
    assert report.table_fragments == 0
    assert report.scanned == 2
    assert len(await raw_edges(db_session)) == 2


async def test_author_list_title_with_real_title_in_raw_gets_the_real_title(
    db_session: AsyncSession,
) -> None:
    """When the stored raw_title is an author list but the raw string also carries the real
    title, the apply stores the real title and keeps the names as authors."""
    citing = await make_citing(db_session, "realtitle")
    raw = (
        "Bradley Efron, Robert J Tibshirani. An Introduction to the Bootstrap. "
        "(1993). Chapman & Hall."
    )
    edge = await add_raw(
        db_session,
        citing,
        raw,
        raw_title="Bradley Efron, Robert J Tibshirani",
    )
    report = await rederive(db_session, apply=True)
    assert report.author_list_titles == 1
    await db_session.refresh(edge)
    assert edge.raw_title == "An Introduction to the Bootstrap"
    assert edge.raw_authors == "B. Efron, R. J. Tibshirani"
    assert edge.raw_year == 1993
    # a second pass changes nothing
    again = await rederive(db_session, apply=True)
    assert again.author_list_titles == 0 and again.filled_title == 0
    assert again.filled_year == 0 and again.filled_authors == 0 and again.table_fragments == 0


async def test_resolved_edges_are_never_scanned(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session, "resolved")
    target = await make_citing(db_session, "t3")
    await add_raw(db_session, citing, "whatever. (2020).", cited_id=target.id)
    report = await rederive(db_session, apply=True)
    assert report.scanned == 0
    count = (await db_session.execute(select(func.count()).select_from(Citation))).scalar_one()
    assert count == 1
