"""Tests for the page-provided PDF candidate in the ``pdf_search`` step: the resolve step keeps
the landing page's ``citation_pdf_url`` as a ``landing_page`` artifact of kind ``other``, and
``pdf_search`` tries it before the id-derived candidates."""

import uuid

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import ExternalIds, Identifier, IdKind, PdfCandidate
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.pipeline.steps.pdf_search import PdfSearchStep

pytestmark = pytest.mark.db

PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024

PAGE_PDF_URL = "https://www.alphaxiv.example.org/pdf/2611.mistral-large-4.pdf"
S2_PDF_URL = "https://oa.example.org/paper.pdf"
DOI = "10.83249/5c31-7598"


def make_ctx(session: AsyncSession, paper_id: uuid.UUID) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


async def test_page_pdf_candidate_is_tried_first(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.OTHER,
            url=PAGE_PDF_URL,
            source=SourceName.LANDING_PAGE,
            label="Landing-page PDF",
        )
    )
    await db_session.flush()
    provider = FakePdfCandidateProvider(
        {
            str(Identifier(kind=IdKind.DOI, value=DOI)): [
                PdfCandidate(url=S2_PDF_URL, source=SourceName.S2)
            ]
        }
    )
    step = PdfSearchStep(pdf_candidates=provider, blob_store=InMemoryBlobStore(), settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(PAGE_PDF_URL).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.pdf_status == PdfStatus.FOUND
    artifacts = (
        (
            await db_session.execute(
                select(Artifact).where(
                    Artifact.paper_id == paper.id, Artifact.kind == ArtifactKind.PDF
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(artifacts) == 1
    assert artifacts[0].url == PAGE_PDF_URL
    assert artifacts[0].source == SourceName.LANDING_PAGE


async def test_page_pdf_candidate_failure_falls_back_to_provider_candidates(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.OTHER,
            url=PAGE_PDF_URL,
            source=SourceName.LANDING_PAGE,
            label="Landing-page PDF",
        )
    )
    await db_session.flush()
    provider = FakePdfCandidateProvider(
        {
            str(Identifier(kind=IdKind.DOI, value=DOI)): [
                PdfCandidate(url=S2_PDF_URL, source=SourceName.S2)
            ]
        }
    )
    step = PdfSearchStep(pdf_candidates=provider, blob_store=InMemoryBlobStore(), settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(PAGE_PDF_URL).mock(return_value=httpx.Response(404))
        router.get(S2_PDF_URL).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    artifacts = (
        (
            await db_session.execute(
                select(Artifact).where(
                    Artifact.paper_id == paper.id, Artifact.kind == ArtifactKind.PDF
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(artifacts) == 1 and artifacts[0].url == S2_PDF_URL


async def test_no_page_candidate_uses_the_provider_only(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    seen_urls: list[str] = []

    class _Recording(FakePdfCandidateProvider):
        async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
            candidates = await super().pdf_candidates(ids)
            seen_urls.extend(c.url for c in candidates)
            return candidates

    provider = _Recording(
        {
            str(Identifier(kind=IdKind.DOI, value=DOI)): [
                PdfCandidate(url=S2_PDF_URL, source=SourceName.S2)
            ]
        }
    )
    step = PdfSearchStep(pdf_candidates=provider, blob_store=InMemoryBlobStore(), settings=settings)
    with respx.mock(assert_all_called=False) as router:
        router.get(S2_PDF_URL).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    assert seen_urls == [S2_PDF_URL]
