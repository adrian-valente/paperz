"""Tests for ``paperz.pipeline.dedup.find_existing`` (T4b, design §4.1 deduplication).

Matching order: external-ID columns (DOI → arXiv → S2 → PMID/PMCID), then ``paper_aliases``,
then the fuzzy rule (pg_trgm similarity ≥ 0.9 + first-author surname + year ±1). The
similarities of the title pairs used below were measured against the test Postgres
(0.93 for the typo pair, 0.85 for the extended-subtitle pair).
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourcePaper,
)
from paperz.models.papers import Author, Paper, PaperAlias, PaperAuthor
from paperz.pipeline.dedup import find_existing


async def make_paper(
    db_session: AsyncSession,
    title: str | None = "A paper",
    *,
    authors: tuple[str, ...] = (),
    year: int | None = None,
    aliases: tuple[tuple[IdKind, str], ...] = (),
    **id_columns: Any,
) -> Paper:
    paper = Paper(title=title, year=year, **id_columns)
    db_session.add(paper)
    await db_session.flush()
    for position, name in enumerate(authors):
        author = Author(name=name)
        db_session.add(author)
        await db_session.flush()
        db_session.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=position))
    for kind, value in aliases:
        db_session.add(PaperAlias(paper_id=paper.id, kind=kind, value=value))
    await db_session.flush()
    return paper


def source_paper(
    *,
    title: str | None = None,
    authors: tuple[str, ...] = (),
    year: int | None = None,
    doi: str | None = None,
    arxiv_id: str | None = None,
    s2_id: str | None = None,
    pmid: str | None = None,
    pmcid: str | None = None,
) -> SourcePaper:
    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=doi, arxiv_id=arxiv_id, s2_id=s2_id, pmid=pmid, pmcid=pmcid),
        title=title,
        authors=[SourceAuthor(name=name) for name in authors],
        year=year,
    )


@pytest.mark.db
@pytest.mark.parametrize(
    ("kind", "column", "value"),
    [
        (IdKind.DOI, "doi", "10.1038/nature12345"),
        (IdKind.ARXIV, "arxiv_id", "1706.03762"),
        (IdKind.S2, "s2_id", "abcdef0123456789abcdef0123456789abcdef01"),
        (IdKind.PMID, "pmid", "29876543"),
        (IdKind.PMCID, "pmcid", "PMC7654321"),
    ],
)
async def test_match_by_id_column(
    db_session: AsyncSession, kind: IdKind, column: str, value: str
) -> None:
    id_columns: dict[str, Any] = {column: value}
    paper = await make_paper(db_session, **id_columns)
    found = await find_existing(db_session, Identifier(kind=kind, value=value))
    assert found is not None and found.id == paper.id


@pytest.mark.db
async def test_id_priority_order_doi_beats_arxiv(db_session: AsyncSession) -> None:
    by_doi = await make_paper(db_session, doi="10.1038/a")
    by_arxiv = await make_paper(db_session, arxiv_id="1706.03762")
    candidate = source_paper(doi="10.1038/a", arxiv_id="1706.03762")
    found = await find_existing(db_session, candidate)
    assert found is not None and found.id == by_doi.id
    assert by_arxiv.id != by_doi.id


@pytest.mark.db
async def test_match_by_alias(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session, aliases=((IdKind.DOI, "10.1101/2020.05.01.123456"),))
    found = await find_existing(
        db_session, Identifier(kind=IdKind.DOI, value="10.1101/2020.05.01.123456")
    )
    assert found is not None and found.id == paper.id


@pytest.mark.db
async def test_column_match_beats_alias(db_session: AsyncSession) -> None:
    by_column = await make_paper(db_session, doi="10.1038/x")
    by_alias = await make_paper(db_session, aliases=((IdKind.DOI, "10.1038/x"),))
    found = await find_existing(db_session, Identifier(kind=IdKind.DOI, value="10.1038/x"))
    assert found is not None and found.id == by_column.id != by_alias.id


@pytest.mark.db
async def test_source_paper_matches_by_id(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session, pmid="12345678")
    found = await find_existing(db_session, source_paper(pmid="12345678", title="Whatever"))
    assert found is not None and found.id == paper.id


@pytest.mark.db
async def test_fuzzy_match_typo_title_and_year_plus_one(db_session: AsyncSession) -> None:
    # similarity(lower titles) = 0.93 >= 0.9; same first-author surname; 2019 vs 2020.
    stored = await make_paper(
        db_session,
        "Deep Residual Learning for Image Recognition",
        authors=("Kaiming He",),
        year=2015,
    )
    candidate = source_paper(
        title="Deep residual learning for image recognitio", authors=("Kaiming He",), year=2016
    )
    found = await find_existing(db_session, candidate)
    assert found is not None and found.id == stored.id


@pytest.mark.db
async def test_fuzzy_match_preprint_vs_published(db_session: AsyncSession) -> None:
    # Identical title (case differs), year 2020 (preprint) vs 2021 (published).
    stored = await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    candidate = source_paper(
        title="attention is all you need", authors=("Vaswani, Ashish",), year=2018
    )
    found = await find_existing(db_session, candidate)
    assert found is not None and found.id == stored.id


@pytest.mark.db
async def test_fuzzy_year_outside_tolerance_does_not_match(db_session: AsyncSession) -> None:
    await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    candidate = source_paper(
        title="attention is all you need", authors=("Ashish Vaswani",), year=2019
    )
    assert await find_existing(db_session, candidate) is None


@pytest.mark.db
async def test_fuzzy_different_first_author_does_not_match(db_session: AsyncSession) -> None:
    await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    candidate = source_paper(
        title="attention is all you need", authors=("Noam Shazeer",), year=2017
    )
    assert await find_existing(db_session, candidate) is None


@pytest.mark.db
async def test_fuzzy_low_similarity_does_not_match(db_session: AsyncSession) -> None:
    # similarity = 0.85 < 0.9: the published subtitle extends the preprint title.
    await make_paper(
        db_session,
        "Learning to Rank for Information Retrieval",
        authors=("Tie-Yan Liu",),
        year=2009,
    )
    candidate = source_paper(
        title="Learning to Rank for Information Retrieval Models",
        authors=("Tie-Yan Liu",),
        year=2009,
    )
    assert await find_existing(db_session, candidate) is None


@pytest.mark.db
async def test_fuzzy_completely_different_title_does_not_match(db_session: AsyncSession) -> None:
    await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    candidate = source_paper(
        title="A Very Completely Different Title About Something Else",
        authors=("Ashish Vaswani",),
        year=2017,
    )
    assert await find_existing(db_session, candidate) is None


@pytest.mark.db
async def test_fuzzy_requires_candidate_title_author_and_year(db_session: AsyncSession) -> None:
    await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    # No year on the incoming record: the ±1 rule cannot be evaluated, no fuzzy match.
    assert (
        await find_existing(
            db_session,
            source_paper(title="attention is all you need", authors=("Ashish Vaswani",)),
        )
        is None
    )
    # No authors: no first-author surname to compare.
    assert (
        await find_existing(db_session, source_paper(title="attention is all you need", year=2017))
        is None
    )


@pytest.mark.db
async def test_identifier_input_does_not_fuzzy_match(db_session: AsyncSession) -> None:
    await make_paper(
        db_session, "Attention Is All You Need", authors=("Ashish Vaswani",), year=2017
    )
    assert (
        await find_existing(db_session, Identifier(kind=IdKind.DOI, value="10.9999/unknown"))
        is None
    )


@pytest.mark.db
async def test_no_match_returns_none(db_session: AsyncSession) -> None:
    await make_paper(db_session, "Some Paper", authors=("A B",), year=2000)
    candidate = source_paper(title="Other Paper", authors=("C D",), year=2001)
    assert await find_existing(db_session, candidate) is None
