"""Tests for the ``resolve`` step's page-metadata fallback and the DataCite fill-in
(papers no catalogue knows).

The URL-only path mocks the publisher page with respx using the hand-made pages under
``tests/pages/`` (an alphaXiv-like page whose DOI appears only in a BibTeX block, ...); the
source clients are ``contracts.fakes`` fakes. No live network.
"""

import uuid
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeSourceClient,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    SourceAuthor,
    SourcePaper,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Author, Paper, PaperAuthor
from paperz.pipeline.base import PermanentStepError
from paperz.pipeline.steps.resolve import ResolveStep

pytestmark = pytest.mark.db

PAGES_DIR = Path(__file__).parent / "pages"

ALPHAXIV_URL = "https://www.alphaxiv.example.org/abs/2611.mistral-large-4"
ALPHAXIV_DOI = "10.83249/5c31-7598"
NO_META_URL = "https://publisher.example/articles/no-meta"


def make_ctx(session: AsyncSession, paper_id: uuid.UUID) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


async def re_paper(session: AsyncSession, paper_id: uuid.UUID) -> Paper:
    return (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


async def url_only_paper(session: AsyncSession, url: str) -> Paper:
    paper = Paper(status=PaperStatus.QUEUED)
    session.add(paper)
    await session.flush()
    session.add(
        Artifact(paper_id=paper.id, kind=ArtifactKind.LANDING_URL, url=url, source=SourceName.HUMAN)
    )
    await session.flush()
    return paper


def alphaxiv_page(*, with_bibtex_doi: bool = True) -> bytes:
    content = (PAGES_DIR / "alphaxiv_like.html").read_bytes()
    if not with_bibtex_doi:
        content = content.replace(b"doi = {10.83249/5c31-7598},", b"")
    return content


def mock_page(router: respx.MockRouter, url: str, content: bytes) -> None:
    router.get(url).mock(
        return_value=httpx.Response(
            200, content=content, headers={"content-type": "text/html; charset=utf-8"}
        )
    )


async def _artifacts(session: AsyncSession, paper_id: uuid.UUID) -> list[Artifact]:
    return list(
        (
            await session.execute(
                select(Artifact).where(Artifact.paper_id == paper_id).order_by(Artifact.created_at)
            )
        )
        .scalars()
        .all()
    )


# ------------------------------------------------------------- case (a): no identifier at all


async def test_page_metadata_fills_a_paper_no_source_knows(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await url_only_paper(db_session, ALPHAXIV_URL)
    s2 = FakeSourceClient(SourceName.S2)
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF)},
        settings=settings,
    )
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, ALPHAXIV_URL, alphaxiv_page(with_bibtex_doi=False))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.doi is None  # no identifier anywhere
    assert row.title == "A Study of Synthetic Reasoning in Large Models"
    assert row.year == 2026
    assert row.publication_date is not None and row.publication_date.isoformat() == "2026-11-03"
    assert row.venue == "Transactions on Synthetic Intelligence"
    assert row.abstract is not None and row.abstract.startswith("We study synthetic reasoning")
    assert row.citation_key is not None
    fs = row.field_sources or {}
    assert fs["title"] == SourceName.LANDING_PAGE
    assert fs["abstract"] == SourceName.LANDING_PAGE
    assert fs["venue"] == SourceName.LANDING_PAGE
    assert fs["year"] == SourceName.LANDING_PAGE
    authors = (
        (await db_session.execute(select(PaperAuthor).where(PaperAuthor.paper_id == row.id)))
        .scalars()
        .all()
    )
    assert len(authors) == 3
    artifacts = await _artifacts(db_session, row.id)
    # The landing URL is kept ...
    landing = [a for a in artifacts if a.kind == ArtifactKind.LANDING_URL]
    assert len(landing) == 1 and landing[0].url == ALPHAXIV_URL
    # ... and the page's PDF URL is kept as a landing_page candidate artifact.
    pdf_candidates = [
        a for a in artifacts if a.kind == ArtifactKind.OTHER and a.source == SourceName.LANDING_PAGE
    ]
    assert len(pdf_candidates) == 1
    assert pdf_candidates[0].url == "https://www.alphaxiv.example.org/pdf/2611.mistral-large-4.pdf"


async def test_page_metadata_without_title_or_authors_fails_readably(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await url_only_paper(db_session, NO_META_URL)
    step = ResolveStep(clients={SourceName.S2: FakeSourceClient(SourceName.S2)}, settings=settings)
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, NO_META_URL, (PAGES_DIR / "no_meta.html").read_bytes())
        with pytest.raises(
            PermanentStepError, match=r"No paper metadata found on publisher\.example"
        ):
            await step.run(make_ctx(db_session, paper.id))


# ------------------------------------------- case (b): an identifier no source knows


async def test_bibtex_doi_no_source_knows_fills_from_the_page(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await url_only_paper(db_session, ALPHAXIV_URL)
    s2 = FakeSourceClient(SourceName.S2)
    crossref = FakeSourceClient(SourceName.CROSSREF)
    datacite = FakeSourceClient(SourceName.DATACITE)
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref, SourceName.DATACITE: datacite},
        settings=settings,
    )
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, ALPHAXIV_URL, alphaxiv_page(with_bibtex_doi=True))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    # The BibTeX DOI was claimed on the paper and stays on it ...
    assert row.doi == ALPHAXIV_DOI
    # ... while the metadata comes from the page.
    assert row.title == "A Study of Synthetic Reasoning in Large Models"
    assert row.year == 2026
    fs = row.field_sources or {}
    assert fs["title"] == SourceName.LANDING_PAGE
    assert fs["doi"] == SourceName.REGEX_EXTRACTED  # claimed from the page, not a source record
    # Every source was asked for the DOI before the page fallback.
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in s2.calls
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in crossref.calls
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in datacite.calls
    artifacts = await _artifacts(db_session, row.id)
    assert any(
        a.kind == ArtifactKind.OTHER and a.source == SourceName.LANDING_PAGE for a in artifacts
    )


async def test_datacite_record_wins_over_the_page_fallback(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await url_only_paper(db_session, ALPHAXIV_URL)
    datacite_record = SourcePaper(
        source=SourceName.DATACITE,
        ids=ExternalIds(doi=ALPHAXIV_DOI),
        title="DataCite Title for the Same DOI",
        authors=[SourceAuthor(name="Ada Venn")],
        year=2026,
        venue="DataCite Venue",
        abstract="DataCite abstract.",
        landing_url="https://www.alphaxiv.example.org/abs/2611.mistral-large-4",
    )
    s2 = FakeSourceClient(SourceName.S2)
    crossref = FakeSourceClient(SourceName.CROSSREF)
    datacite = FakeSourceClient(SourceName.DATACITE, [datacite_record])
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref, SourceName.DATACITE: datacite},
        settings=settings,
    )
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, ALPHAXIV_URL, alphaxiv_page(with_bibtex_doi=True))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.doi == ALPHAXIV_DOI
    assert row.title == "DataCite Title for the Same DOI"
    assert row.venue == "DataCite Venue"
    fs = row.field_sources or {}
    assert fs["title"] == SourceName.DATACITE
    assert fs["venue"] == SourceName.DATACITE
    # DataCite was asked only after S2 and Crossref both missed.
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in s2.calls
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in crossref.calls
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in datacite.calls


async def test_page_fills_what_the_catalogue_left_empty(
    db_session: AsyncSession, settings: Settings
) -> None:
    """DataCite answers without an abstract: the page's abstract fills it (``landing_page``),
    while the title and the author list stay DataCite's."""
    paper = await url_only_paper(db_session, ALPHAXIV_URL)
    datacite_record = SourcePaper(
        source=SourceName.DATACITE,
        ids=ExternalIds(doi=ALPHAXIV_DOI),
        title="DataCite Title for the Same DOI",
        authors=[SourceAuthor(name="Ada Venn")],
        year=2026,
        venue="DataCite Venue",
        landing_url=ALPHAXIV_URL,
    )
    step = ResolveStep(
        clients={
            SourceName.S2: FakeSourceClient(SourceName.S2),
            SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF),
            SourceName.DATACITE: FakeSourceClient(SourceName.DATACITE, [datacite_record]),
        },
        settings=settings,
    )
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, ALPHAXIV_URL, alphaxiv_page(with_bibtex_doi=True))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "DataCite Title for the Same DOI"
    assert row.abstract is not None and row.abstract.startswith("We study synthetic reasoning")
    fs = row.field_sources or {}
    assert fs["title"] == SourceName.DATACITE
    assert fs["abstract"] == SourceName.LANDING_PAGE
    authors = (
        (
            await db_session.execute(
                select(Author.name)
                .join(PaperAuthor, PaperAuthor.author_id == Author.id)
                .where(PaperAuthor.paper_id == paper.id)
            )
        )
        .scalars()
        .all()
    )
    assert list(authors) == ["Ada Venn"]


async def test_datacite_not_called_when_s2_already_knows_the_paper(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await url_only_paper(db_session, ALPHAXIV_URL)
    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=ALPHAXIV_DOI),
        title="S2 Title",
        authors=[SourceAuthor(name="Ada Venn")],
        year=2026,
        venue="S2 Venue",
        abstract="S2 abstract.",
        landing_url=ALPHAXIV_URL,
    )
    s2 = FakeSourceClient(SourceName.S2, [s2_record])
    crossref = FakeSourceClient(SourceName.CROSSREF)
    datacite = FakeSourceClient(SourceName.DATACITE)
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref, SourceName.DATACITE: datacite},
        settings=settings,
    )
    with respx.mock(assert_all_called=False) as router:
        mock_page(router, ALPHAXIV_URL, alphaxiv_page(with_bibtex_doi=True))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "S2 Title"
    # A fully known paper: no metadata fill-in call at all, DataCite included (only the
    # reference-list fallback may still ask the fill-in clients for get_references).
    assert all(call[0] != "get_paper" for call in datacite.calls)
    assert all(call[0] != "get_paper" for call in crossref.calls)
    assert (row.field_sources or {})["title"] == SourceName.S2


async def test_datacite_called_after_crossref_miss_for_partial_s2_record(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=ALPHAXIV_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=ALPHAXIV_DOI),
        title="S2 Title Without Abstract",
        authors=[SourceAuthor(name="Ada Venn")],
        year=2026,
    )
    datacite_record = SourcePaper(
        source=SourceName.DATACITE,
        ids=ExternalIds(doi=ALPHAXIV_DOI),
        abstract="DataCite abstract filling the gap.",
    )
    s2 = FakeSourceClient(SourceName.S2, [s2_record])
    crossref = FakeSourceClient(SourceName.CROSSREF)
    datacite = FakeSourceClient(SourceName.DATACITE, [datacite_record])
    step = ResolveStep(
        clients={SourceName.S2: s2, SourceName.CROSSREF: crossref, SourceName.DATACITE: datacite},
        settings=settings,
    )
    result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "S2 Title Without Abstract"  # S2 value kept
    assert row.abstract == "DataCite abstract filling the gap."
    assert (row.field_sources or {})["abstract"] == SourceName.DATACITE
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in crossref.calls
    assert ("get_paper", Identifier(kind=IdKind.DOI, value=ALPHAXIV_DOI)) in datacite.calls
