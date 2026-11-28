"""Unit tests for the ``pdf_search`` step (``paperz.pipeline.steps.pdf_search``; T7).

PDF downloads are mocked with respx; the blob store is the in-memory fake. Database tests use
the ``db_session`` fixture. No live network.
"""

import uuid

import httpx
import pytest
import respx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.events import ExplorationRunChanged
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    SourceUnavailable,
)
from paperz.core.settings import Settings
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.pipeline.steps.pdf_search import PdfSearchStep

pytestmark = pytest.mark.db

# 25 KB of plausible PDF bytes: above the 10 KB minimum.
PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024

DOI = "10.5555/t7-pdf"
PDF_URL = f"https://pdf.example/{DOI}.pdf"


def make_ctx(
    session: AsyncSession,
    paper_id: uuid.UUID,
    *,
    run_id: uuid.UUID | None = None,
    publisher: RecordingPublisher | None = None,
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=run_id,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=publisher or RecordingPublisher(),
    )


def make_step(
    settings: Settings,
    candidates: dict[str, list[PdfCandidate]] | None = None,
    store: InMemoryBlobStore | None = None,
) -> PdfSearchStep:
    return PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider(candidates),
        blob_store=store or InMemoryBlobStore(),
        settings=settings,
    )


async def test_pdf_search_continues_when_pdf_already_there(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UPLOADED)
    db_session.add(paper)
    await db_session.flush()

    class _MustNotBeCalled(FakePdfCandidateProvider):
        async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
            raise AssertionError("provider must not be called when a PDF already exists")

    step = PdfSearchStep(
        pdf_candidates=_MustNotBeCalled(), blob_store=InMemoryBlobStore(), settings=settings
    )
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"


async def test_pdf_search_fetches_validates_and_stores_pdf(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    store = InMemoryBlobStore()
    step = make_step(
        settings,
        {
            str(Identifier(kind=IdKind.DOI, value=DOI)): [
                PdfCandidate(url=PDF_URL, source=SourceName.S2)
            ]
        },
        store=store,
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
    assert artifacts[0].url == PDF_URL
    assert artifacts[0].sha256 is not None and artifacts[0].storage_key is not None
    assert await store.exists(artifacts[0].storage_key)


async def test_pdf_search_parks_needs_pdf_and_refreshes_run(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    run = ExplorationRun(seed_paper_id=paper.id, max_depth=2, state=ExplorationRunState.ACTIVE)
    db_session.add(run)
    await db_session.flush()
    db_session.add(
        QueueItem(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=1,
            exploration_run_id=run.id,
            state=QueueItemState.QUEUED,
        )
    )
    await db_session.flush()
    publisher = RecordingPublisher()
    step = make_step(settings, candidates={})  # no OA copy anywhere

    result = await step.run(make_ctx(db_session, paper.id, run_id=run.id, publisher=publisher))

    assert result.outcome == "park"
    assert result.reason == "needs_pdf"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF
    assert row.pdf_status == PdfStatus.NOT_FOUND
    refreshed = (
        await db_session.execute(select(ExplorationRun).where(ExplorationRun.id == run.id))
    ).scalar_one()
    assert refreshed.counts == {
        "discovered": 1,
        "queued": 0,
        "ready": 0,
        "needs_pdf": 1,
        "failed": 0,
        "unexplored": 0,
    }
    # The run still has an open (parked) item: not done yet, but the event was published.
    assert refreshed.state == ExplorationRunState.ACTIVE
    events = [e for e in publisher.events if isinstance(e, ExplorationRunChanged)]
    assert len(events) == 1
    assert events[0].run_id == run.id
    assert events[0].counts["needs_pdf"] == 1


class _UnavailableProvider(FakePdfCandidateProvider):
    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        raise SourceUnavailable(SourceName.S2, retry_after_s=120.0)


async def test_pdf_search_propagates_source_unavailable(
    db_session: AsyncSession, settings: Settings
) -> None:
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    step = PdfSearchStep(
        pdf_candidates=_UnavailableProvider(), blob_store=InMemoryBlobStore(), settings=settings
    )
    with pytest.raises(SourceUnavailable):
        await step.run(make_ctx(db_session, paper.id))
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    # Not parked as needs_pdf during an outage.
    assert row.status == PaperStatus.PDF_SEARCH


# --- B1 review: Unpaywall second pass when all first-pass candidates fail -----------------

UNPAYWALL_PDF_URL = "https://cdn.unpaywall.example.org/paper.pdf"


class _SecondPassProvider(FakePdfCandidateProvider):
    """A provider with a first-pass candidate list and an ``unpaywall_candidates`` second pass."""

    def __init__(self, first: list[PdfCandidate], second: list[PdfCandidate]) -> None:
        super().__init__({})
        self._first = first
        self._second = second
        self.second_pass_calls = 0

    async def pdf_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        return list(self._first)

    async def unpaywall_candidates(self, ids: ExternalIds) -> list[PdfCandidate]:
        self.second_pass_calls += 1
        return list(self._second)


async def test_pdf_search_unpaywall_second_pass_recovers_a_failed_first_pass(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Every first-pass candidate fails download/validation (HTML page): the step then queries
    Unpaywall and tries its candidates before declaring needs_pdf."""
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    provider = _SecondPassProvider(
        first=[PdfCandidate(url=PDF_URL, source=SourceName.S2)],
        second=[PdfCandidate(url=UNPAYWALL_PDF_URL, source=SourceName.UNPAYWALL)],
    )
    step = PdfSearchStep(pdf_candidates=provider, blob_store=InMemoryBlobStore(), settings=settings)

    with respx.mock(assert_all_called=False) as router:
        router.get(PDF_URL).mock(
            return_value=httpx.Response(
                200, content=b"<html>not a pdf</html>", headers={"content-type": "text/html"}
            )
        )
        router.get(UNPAYWALL_PDF_URL).mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "continue"
    assert provider.second_pass_calls == 1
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
    assert len(artifacts) == 1 and artifacts[0].url == UNPAYWALL_PDF_URL
    assert artifacts[0].source == SourceName.UNPAYWALL


async def test_pdf_search_second_pass_without_candidates_still_parks(
    db_session: AsyncSession, settings: Settings
) -> None:
    """The second pass runs but finds nothing: the paper still parks as needs_pdf."""
    paper = Paper(doi=DOI, status=PaperStatus.PDF_SEARCH, pdf_status=PdfStatus.UNKNOWN)
    db_session.add(paper)
    await db_session.flush()
    provider = _SecondPassProvider(
        first=[PdfCandidate(url=PDF_URL, source=SourceName.S2)],
        second=[],
    )
    step = PdfSearchStep(pdf_candidates=provider, blob_store=InMemoryBlobStore(), settings=settings)

    with respx.mock(assert_all_called=False) as router:
        router.get(PDF_URL).mock(return_value=httpx.Response(404, request=None))
        result = await step.run(make_ctx(db_session, paper.id))

    assert result.outcome == "park" and result.reason == "needs_pdf"
    assert provider.second_pass_calls == 1
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.status == PaperStatus.NEEDS_PDF and row.pdf_status == PdfStatus.NOT_FOUND
