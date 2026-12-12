"""Tests for ``paperz.pipeline.upsert.upsert_paper``: fill-only updates with
``field_sources`` provenance, author merging, landing artifacts, citation keys, merge on ID
conflict, and safety of concurrent inserts of the same DOI (API vs. worker)."""

import asyncio
import uuid
from datetime import date

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Author, Paper, PaperAlias, PaperAuthor
from paperz.pipeline.upsert import normalize_orcid, upsert_paper


def source_paper(
    *,
    source: SourceName = SourceName.S2,
    title: str | None = "Attention Is All You Need",
    authors: tuple[str, ...] = ("Ashish Vaswani", "Noam Shazeer"),
    year: int | None = 2017,
    venue: str | None = "NeurIPS",
    abstract: str | None = "The dominant sequence transduction models ...",
    landing_url: str | None = "https://arxiv.org/abs/1706.03762",
    doi: str | None = None,
    arxiv_id: str | None = None,
    s2_id: str | None = None,
    pmid: str | None = None,
    pmcid: str | None = None,
) -> SourcePaper:
    return SourcePaper(
        source=source,
        ids=ExternalIds(doi=doi, arxiv_id=arxiv_id, s2_id=s2_id, pmid=pmid, pmcid=pmcid),
        title=title,
        authors=[SourceAuthor(name=name) for name in authors],
        year=year,
        venue=venue,
        abstract=abstract,
        publication_date=date(2017, 6, 12) if year == 2017 else None,
        landing_url=landing_url,
    )


async def paper_author_names(db_session: AsyncSession, paper_id: uuid.UUID) -> list[str]:
    rows = (
        (
            await db_session.execute(
                select(Author.name)
                .join(PaperAuthor, PaperAuthor.author_id == Author.id)
                .where(PaperAuthor.paper_id == paper_id)
                .order_by(PaperAuthor.position)
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


@pytest.mark.db
async def test_create_paper_from_source(db_session: AsyncSession) -> None:
    result = await upsert_paper(db_session, source_paper(arxiv_id="1706.03762"))
    paper = result.paper
    assert result.created is True
    assert paper.title == "Attention Is All You Need"
    assert paper.year == 2017
    assert paper.venue == "NeurIPS"
    assert paper.abstract is not None
    assert paper.publication_date == date(2017, 6, 12)
    assert paper.arxiv_id == "1706.03762"
    assert (
        paper.status is PaperStatus.UNPROCESSED
    )  # a new paper is a reference until added  # untouched default
    # Every filled field records its source (design §13.1).
    fs = paper.field_sources or {}
    assert fs["title"] == SourceName.S2
    assert fs["abstract"] == SourceName.S2
    assert fs["arxiv_id"] == SourceName.S2
    # Authors linked in order.
    assert await paper_author_names(db_session, paper.id) == [
        "Ashish Vaswani",
        "Noam Shazeer",
    ]
    positions = (
        (
            await db_session.execute(
                select(PaperAuthor.position)
                .where(PaperAuthor.paper_id == paper.id)
                .order_by(PaperAuthor.position)
            )
        )
        .scalars()
        .all()
    )
    assert list(positions) == [0, 1]
    # Landing URL artifact.
    artifacts = (
        (await db_session.execute(select(Artifact).where(Artifact.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(artifacts) == 1
    assert artifacts[0].kind == ArtifactKind.LANDING_URL
    assert artifacts[0].url == "https://arxiv.org/abs/1706.03762"
    assert artifacts[0].source == SourceName.S2
    # Citation key assigned: surnameYearFirstword.
    assert paper.citation_key == "vaswani2017attention"


@pytest.mark.db
async def test_upsert_existing_fills_only_and_never_overwrites(db_session: AsyncSession) -> None:
    first = await upsert_paper(
        db_session, source_paper(arxiv_id="1706.03762", venue=None, abstract=None)
    )
    paper_id = first.paper.id
    # A second source reports a different title/venue but fills abstract.
    second = await upsert_paper(
        db_session,
        source_paper(
            source=SourceName.CROSSREF,
            title="Attention is all you need (published version)",
            venue="Advances in Neural Information Processing Systems",
            abstract="We fill the abstract now.",
            arxiv_id="1706.03762",
            landing_url="https://papers.nips.cc/paper/7181",
        ),
    )
    assert second.created is False
    assert second.paper.id == paper_id
    paper = second.paper
    # Non-empty fields are never overwritten ...
    assert paper.title == "Attention Is All You Need"
    # ... only empty ones are filled.
    assert paper.abstract == "We fill the abstract now."
    assert paper.venue == "Advances in Neural Information Processing Systems"
    fs = paper.field_sources or {}
    assert fs["title"] == SourceName.S2  # provenance of the original value kept
    assert fs["abstract"] == SourceName.CROSSREF
    assert fs["venue"] == SourceName.CROSSREF
    # A second, different landing URL is added as another artifact.
    artifacts = (
        (await db_session.execute(select(Artifact).where(Artifact.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert {a.url for a in artifacts} == {
        "https://arxiv.org/abs/1706.03762",
        "https://papers.nips.cc/paper/7181",
    }


@pytest.mark.db
async def test_repeated_upsert_does_not_duplicate_landing_artifact(
    db_session: AsyncSession,
) -> None:
    sp = source_paper(arxiv_id="1706.03762")
    await upsert_paper(db_session, sp)
    await upsert_paper(db_session, sp)
    count = (
        await db_session.execute(
            select(func.count())
            .select_from(Artifact)
            .where(Artifact.kind == ArtifactKind.LANDING_URL)
        )
    ).scalar_one()
    assert count == 1


@pytest.mark.db
async def test_upsert_fills_missing_external_id(db_session: AsyncSession) -> None:
    await upsert_paper(db_session, source_paper(arxiv_id="1706.03762"))
    result = await upsert_paper(
        db_session, source_paper(arxiv_id="1706.03762", doi="10.48550/arxiv.1706.03762")
    )
    paper = result.paper
    assert result.created is False
    assert paper.doi == "10.48550/arxiv.1706.03762"
    assert (paper.field_sources or {})["doi"] == SourceName.S2


@pytest.mark.db
async def test_upsert_merges_when_id_owned_by_other_paper(db_session: AsyncSession) -> None:
    # P1 known by arXiv only; P2 known by DOI only. A source carrying both IDs matches P2 first
    # (DOI has priority in find_existing), then claims the arXiv ID, which is owned by P1 —
    # so P1 is merged into P2.
    p1 = (await upsert_paper(db_session, source_paper(arxiv_id="1706.03762"))).paper
    p2 = (
        await upsert_paper(
            db_session,
            source_paper(
                title="Completely Different Title",
                authors=("Someone Else",),
                year=2001,
                doi="10.48550/arxiv.1706.03762",
                landing_url=None,
            ),
        )
    ).paper
    p1_id, p2_id = p1.id, p2.id
    result = await upsert_paper(
        db_session, source_paper(arxiv_id="1706.03762", doi="10.48550/arxiv.1706.03762")
    )
    assert result.created is False
    assert result.paper.id == p2_id
    assert result.paper.doi == "10.48550/arxiv.1706.03762"
    assert result.paper.arxiv_id == "1706.03762"
    # P1 is gone; nothing references it anymore.
    assert (
        await db_session.execute(select(func.count()).select_from(Paper).where(Paper.id == p1_id))
    ).scalar_one() == 0
    # P2's own fields were not overwritten by P1's.
    assert result.paper.title == "Completely Different Title"


@pytest.mark.db
async def test_authors_merged_by_orcid_not_duplicated(db_session: AsyncSession) -> None:
    sp1 = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(arxiv_id="1706.03762"),
        title="Attention Is All You Need",
        authors=[SourceAuthor(name="Ashish Vaswani", orcid="0000-0003-1234-5678")],
        year=2017,
    )
    sp2 = SourcePaper(
        source=SourceName.CROSSREF,
        ids=ExternalIds(arxiv_id="1706.03762"),
        title="Attention is all you need",
        authors=[
            SourceAuthor(name="A. Vaswani", orcid="0000-0003-1234-5678"),  # same ORCID
            SourceAuthor(name="Noam Shazeer"),  # new author
        ],
        year=2017,
    )
    r1 = await upsert_paper(db_session, sp1)
    r2 = await upsert_paper(db_session, sp2)
    assert r1.paper.id == r2.paper.id
    author_count = (await db_session.execute(select(func.count()).select_from(Author))).scalar_one()
    assert author_count == 2  # Vaswani (matched by ORCID) + Shazeer
    assert await paper_author_names(db_session, r1.paper.id) == [
        "Ashish Vaswani",
        "Noam Shazeer",
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0000-0002-1825-0097", "0000-0002-1825-0097"),
        ("http://orcid.org/0000-0002-1825-009x", "0000-0002-1825-009X"),
        ("https://orcid.org/0000-0002-1825-009X", "0000-0002-1825-009X"),
        ("not an orcid", None),
        ("", None),
        (None, None),
    ],
)
def test_normalize_orcid(raw: str | None, expected: str | None) -> None:
    assert normalize_orcid(raw) == expected


@pytest.mark.db
async def test_crossref_url_form_orcid_is_stored_bare_and_matches(db_session: AsyncSession) -> None:
    # Regression: Crossref's ``http://orcid.org/...`` form overflowed authors.orcid (19 chars).
    sp1 = SourcePaper(
        source=SourceName.CROSSREF,
        ids=ExternalIds(doi="10.1073/pnas.1712592114"),
        title="Identification of sialic acid-binding function",
        authors=[SourceAuthor(name="Jane Doe", orcid="http://orcid.org/0000-0002-1825-009x")],
    )
    sp2 = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi="10.1038/s41586-020-2951-z"),
        title="Another paper",
        authors=[SourceAuthor(name="J. Doe", orcid="0000-0002-1825-009X")],
    )
    await upsert_paper(db_session, sp1)
    await upsert_paper(db_session, sp2)
    orcids = (await db_session.execute(select(Author.orcid))).scalars().all()
    assert orcids == ["0000-0002-1825-009X"]


@pytest.mark.db
async def test_upsert_matches_existing_by_fuzzy_title(db_session: AsyncSession) -> None:
    await upsert_paper(
        db_session,
        source_paper(doi="10.48550/arxiv.1706.03762", arxiv_id=None),
    )
    # Second source knows no IDs, only a near-identical title + first author + year.
    result = await upsert_paper(
        db_session,
        source_paper(
            title="attention is all you need", authors=("Vaswani, Ashish",), year=2018, doi=None
        ),
    )
    assert result.created is False
    assert result.paper.doi == "10.48550/arxiv.1706.03762"


@pytest.mark.db
async def test_concurrent_upsert_same_doi_single_row(settings: Settings) -> None:
    """The API and the worker upsert the same DOI concurrently: INSERT ... ON CONFLICT DO
    NOTHING + re-read means exactly one row, and both calls return it.

    Runs on committed data with its own engine (the ``db_session`` fixture rolls back), and
    cleans up afterwards.
    """
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    suffix = uuid.uuid4().hex[:12]
    doi = f"10.9999/t4b-concurrent-{suffix}"
    author_name = f"Con Curry {suffix}"
    sp = source_paper(
        doi=doi, title=f"Concurrent Paper {suffix}", authors=(author_name,), landing_url=None
    )
    try:
        async with sessionmaker() as s1, sessionmaker() as s2:
            t1 = asyncio.create_task(upsert_paper(s1, sp))
            await asyncio.sleep(0.5)  # let session 1 insert first
            t2 = asyncio.create_task(upsert_paper(s2, sp))
            r1 = await asyncio.wait_for(t1, timeout=15)
            await s1.commit()  # releases session 2's ON CONFLICT wait
            r2 = await asyncio.wait_for(t2, timeout=15)
            await s2.commit()
        # Exactly one of the two won the insert race; both resolved to the same row.
        assert r1.created != r2.created
        assert r1.paper.id == r2.paper.id
        async with sessionmaker() as s:
            count = (
                await s.execute(select(func.count()).select_from(Paper).where(Paper.doi == doi))
            ).scalar_one()
            assert count == 1
            paper = (await s.execute(select(Paper).where(Paper.doi == doi))).scalar_one()
            assert paper.citation_key is not None
            # both sessions' work landed on the one row
            assert paper.abstract == "The dominant sequence transduction models ..."
    finally:
        async with sessionmaker() as s:
            await s.execute(delete(PaperAlias).where(PaperAlias.value == doi))
            await s.execute(delete(Paper).where(Paper.doi == doi))  # cascades to the rest
            await s.execute(delete(Author).where(Author.name == author_name))
            await s.commit()
        await engine.dispose()
