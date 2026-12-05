"""R7 tests for the post-resolve citation-key computation in ``paperz.pipeline.steps.resolve``:
the key is computed once the step fills the paper's metadata, and recomputed when the stored
key was a placeholder (built while author/year/title was missing)."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.pipeline.steps.resolve import ResolveStep

pytestmark = pytest.mark.db

ARXIV_ID = "2612.04257"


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


async def re_paper(session: AsyncSession, paper_id: uuid.UUID) -> Paper:
    return (await session.execute(select(Paper).where(Paper.id == paper_id))).scalar_one()


def full_record() -> SourcePaper:
    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(arxiv_id=ARXIV_ID),
        title="Freehand Tracking",
        authors=[SourceAuthor(name="Ada Lovelace")],
        year=2026,
        abstract="An abstract.",
    )


@pytest.mark.db
async def test_resolve_computes_key_once_metadata_is_filled(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Added by identifier (no metadata, no key): after resolve fills title/author/year, the
    paper gets its real key."""
    paper = Paper(arxiv_id=ARXIV_ID, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    assert paper.citation_key is None

    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [full_record()])},
        settings=settings,
    )
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.title == "Freehand Tracking"
    assert row.citation_key == "lovelace2026freehand"


@pytest.mark.db
async def test_resolve_recomputes_placeholder_key(
    db_session: AsyncSession, settings: Settings
) -> None:
    """A paper stuck with an add-time placeholder key (``anonnd...``) is renamed to the key its
    filled metadata gives once resolve runs."""
    paper = Paper(
        arxiv_id=ARXIV_ID,
        title="Freehand Tracking",
        citation_key="anonndfreehand",
        status=PaperStatus.QUEUED,
    )
    db_session.add(paper)
    await db_session.flush()

    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [full_record()])},
        settings=settings,
    )
    await step.run(make_ctx(db_session, paper.id))
    row = await re_paper(db_session, paper.id)
    assert row.year == 2026
    assert row.citation_key == "lovelace2026freehand"


@pytest.mark.db
async def test_resolve_keeps_null_key_when_no_source_has_metadata(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Even after resolve, a paper no source could describe (no title, no author) keeps NULL —
    it gets a key only once its metadata allows one."""
    paper = Paper(arxiv_id=ARXIV_ID, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()

    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [])}, settings=settings
    )
    result = await step.run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    row = await re_paper(db_session, paper.id)
    assert row.citation_key is None
