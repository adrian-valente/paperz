"""T48: the ``pdf_search`` step records ``papers.pdf_searched_at`` on every search it runs (sprint
4; migration 0017) — found or not — and leaves it untouched when the paper already has a PDF (no
search runs). Same harness as ``test_steps_pdf_search.py``: respx-mocked downloads, in-memory blob
store, no live network.
"""

import uuid
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import Identifier, IdKind, PdfCandidate
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.pipeline.steps.pdf_search import PdfSearchStep

pytestmark = pytest.mark.db

PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024
DOI = "10.5555/t48-pdf"
PDF_URL = f"https://pdf.example/{DOI}.pdf"


def make_ctx(session: AsyncSession, paper_id: uuid.UUID) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=None,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


def make_step(
    settings: Settings, candidates: dict[str, list[PdfCandidate]] | None = None
) -> PdfSearchStep:
    return PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider(candidates),
        blob_store=InMemoryBlobStore(),
        settings=settings,
    )


async def _paper(
    db_session: AsyncSession, pdf_status: PdfStatus = PdfStatus.UNKNOWN, **kwargs: Any
) -> Paper:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=pdf_status, **kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def test_t48_pdf_search_sets_pdf_searched_at_when_it_finds_a_pdf(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await _paper(db_session)
    assert paper.pdf_searched_at is None
    step = make_step(
        settings,
        {
            str(Identifier(kind=IdKind.DOI, value=DOI)): [
                PdfCandidate(url=PDF_URL, source=SourceName.S2)
            ]
        },
    )
    with respx.mock(assert_all_called=False) as router:
        router.get(PDF_URL).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.pdf_status == PdfStatus.FOUND
    assert row.pdf_searched_at is not None


async def test_t48_pdf_search_sets_pdf_searched_at_when_it_parks(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await _paper(db_session)
    step = make_step(settings, candidates={})  # no OA copy anywhere
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "park" and result.reason == "needs_pdf"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF
    assert row.pdf_searched_at is not None


async def test_t48_pdf_search_does_not_touch_pdf_searched_at_when_pdf_already_there(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = await _paper(db_session, pdf_status=PdfStatus.UPLOADED)
    step = make_step(settings, candidates={})
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"  # no search ran
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.pdf_searched_at is None
