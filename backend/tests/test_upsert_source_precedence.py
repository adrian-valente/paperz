"""Tests for the one exception to ``upsert_paper``'s fill-only rule: ``landing_page`` metadata
(read off a paper's own page) is replaced by a later catalogue record. It never overwrites a
catalogue value or a human edit, ``datacite`` is fill-only like ``crossref``, and metadata parsed
from PDFs (``regex_extracted``, GROBID references) never overwrites a catalogue value."""

import uuid
from datetime import date

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.pipeline.upsert import upsert_paper

pytestmark = pytest.mark.db

LANDING_URL = "https://www.alphaxiv.example.org/abs/2611.mistral-large-4"
DOI = "10.83249/5c31-7598"


def landing_record() -> SourcePaper:
    return SourcePaper(
        source=SourceName.LANDING_PAGE,
        ids=ExternalIds(doi=DOI),
        title="Page Title",
        authors=[SourceAuthor(name="Ada Venn")],
        year=2026,
        venue="Page Venue",
        abstract="Page abstract.",
        publication_date=date(2026, 11, 3),
        landing_url=LANDING_URL,
    )


def catalogue_record() -> SourcePaper:
    return SourcePaper(
        source=SourceName.CROSSREF,
        ids=ExternalIds(doi=DOI),
        title="Catalogue Title",
        authors=[SourceAuthor(name="Ada Venn"), SourceAuthor(name="Grace Hopper")],
        year=2027,
        venue="Catalogue Venue",
        abstract="Catalogue abstract.",
        publication_date=date(2027, 1, 5),
        landing_url=f"https://doi.org/{DOI}",
    )


async def author_names(db_session: AsyncSession, paper_id: uuid.UUID) -> list[str]:
    return list(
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


async def test_landing_page_never_overwrites_a_catalogue_value(
    db_session: AsyncSession,
) -> None:
    first = await upsert_paper(db_session, catalogue_record())
    paper_id = first.paper.id
    second = await upsert_paper(db_session, landing_record())
    assert second.created is False and second.paper.id == paper_id
    paper = second.paper
    assert paper.title == "Catalogue Title"
    assert paper.venue == "Catalogue Venue"
    assert paper.abstract == "Catalogue abstract."
    fs = paper.field_sources or {}
    assert fs["title"] == SourceName.CROSSREF
    assert fs["venue"] == SourceName.CROSSREF
    assert fs["doi"] == SourceName.CROSSREF
    # The page's authors are appended, not replacing the catalogue list.
    assert await author_names(db_session, paper_id) == ["Ada Venn", "Grace Hopper"]


async def test_later_catalogue_record_overwrites_landing_page_values(
    db_session: AsyncSession,
) -> None:
    first = await upsert_paper(db_session, landing_record())
    paper_id = first.paper.id
    assert first.created is True
    second = await upsert_paper(db_session, catalogue_record())
    assert second.created is False and second.paper.id == paper_id
    paper = second.paper
    assert paper.title == "Catalogue Title"
    assert paper.venue == "Catalogue Venue"
    assert paper.abstract == "Catalogue abstract."
    assert paper.year == 2027
    assert paper.publication_date == date(2027, 1, 5)
    assert paper.doi == DOI
    fs = paper.field_sources or {}
    assert fs["title"] == SourceName.CROSSREF
    assert fs["venue"] == SourceName.CROSSREF
    assert fs["abstract"] == SourceName.CROSSREF
    assert fs["year"] == SourceName.CROSSREF
    # The landing-page author list is replaced by the catalogue one.
    assert await author_names(db_session, paper_id) == ["Ada Venn", "Grace Hopper"]


async def test_datacite_ranks_like_crossref_fill_only(
    db_session: AsyncSession,
) -> None:
    first = await upsert_paper(db_session, catalogue_record())
    paper_id = first.paper.id
    datacite = catalogue_record().model_copy(
        update={"source": SourceName.DATACITE, "title": "DataCite Title", "venue": "DataCite Venue"}
    )
    second = await upsert_paper(db_session, datacite)
    paper = second.paper
    assert paper.id == paper_id
    # Equal rank: the existing catalogue value wins, only empty fields are filled.
    assert paper.title == "Catalogue Title"
    assert paper.venue == "Catalogue Venue"
    assert (paper.field_sources or {})["title"] == SourceName.CROSSREF


async def test_human_edit_is_never_overwritten_by_landing_page_or_catalogue(
    db_session: AsyncSession,
) -> None:
    first = await upsert_paper(db_session, landing_record())
    paper_id = first.paper.id
    human = catalogue_record().model_copy(
        update={"source": SourceName.HUMAN, "title": "Human Title", "venue": "Human Venue"}
    )
    edited = await upsert_paper(db_session, human)
    assert edited.paper.id == paper_id
    assert edited.paper.title == "Human Title"
    # A later catalogue record (and the page) cannot overwrite the human edit.
    await upsert_paper(db_session, catalogue_record())
    await upsert_paper(db_session, landing_record())
    paper = (await db_session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()
    assert paper.title == "Human Title"
    assert paper.venue == "Human Venue"
    fs = paper.field_sources or {}
    assert fs["title"] == SourceName.HUMAN
    assert fs["venue"] == SourceName.HUMAN


async def test_pdf_parsed_reference_never_overwrites_a_catalogue_value(
    db_session: AsyncSession,
) -> None:
    """A GROBID reference (``regex_extracted``) matched to a paper Semantic Scholar described
    keeps the catalogue values, and does not replace a landing-page value either."""
    s2 = catalogue_record().model_copy(update={"source": SourceName.S2})
    first = await upsert_paper(db_session, s2)
    grobid = SourcePaper(
        source=SourceName.REGEX_EXTRACTED,
        ids=ExternalIds(doi=DOI),
        title="catalogue title (garbled by PDF parsing)",
        authors=[SourceAuthor(name="A. Venn")],
        year=2020,
        venue="Proc.",
    )
    second = await upsert_paper(db_session, grobid)
    paper = second.paper
    assert paper.id == first.paper.id
    assert paper.title == "Catalogue Title"
    assert paper.year == 2027
    assert paper.venue == "Catalogue Venue"
    assert (paper.field_sources or {})["title"] == SourceName.S2
    assert await author_names(db_session, paper.id) == ["Ada Venn", "Grace Hopper", "A. Venn"]

    other_doi = "10.83249/aaaa-bbbb"
    page = await upsert_paper(
        db_session, landing_record().model_copy(update={"ids": ExternalIds(doi=other_doi)})
    )
    parsed = await upsert_paper(
        db_session, grobid.model_copy(update={"ids": ExternalIds(doi=other_doi)})
    )
    assert parsed.paper.id == page.paper.id
    assert parsed.paper.title == "Page Title"
    assert (parsed.paper.field_sources or {})["title"] == SourceName.LANDING_PAGE
