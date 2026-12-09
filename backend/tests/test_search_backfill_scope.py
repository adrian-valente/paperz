"""The embedding backfill covers only papers that went through the pipeline.

A reference can be created but never processed (status ``queued``, no queue item,
``pdf_status`` unknown); the resolved-only library scope already hides it. A backfill reprocess
item completing on such a paper would give it a terminal status (``ready`` when the PDF status is
not ``not_found``) without the paper ever being resolved or searched for a PDF. So the backfill
selects ``ready`` and ``needs_pdf`` papers only.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, QueueItemState
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.base import terminal_paper_status
from paperz.search.backfill import enqueue_embedding_backfill, stale_embedding_papers
from paperz.search.scope import library_predicate
from tests.test_search_support import make_paper

pytestmark = pytest.mark.db


async def test_backfill_skips_never_processed_library_papers(db_session: AsyncSession) -> None:
    unprocessed = await make_paper(
        db_session,
        title="A depth-0 reference that was never processed",
        abstract="About attention.",
        status=PaperStatus.QUEUED,
        pdf_status=PdfStatus.UNKNOWN,
        min_depth=0,
        is_seed=False,
    )
    parked = await make_paper(
        db_session,
        title="A paywalled paper",
        abstract="About attention, without a PDF.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )

    # The parked needs_pdf paper is in the Library scope (resolved-only predicate — its status
    # moved past the queue); the never-processed one is not (still ``queued``, no resolve
    # ``step_timings`` row).
    in_library = set(
        (
            await db_session.execute(select(Paper.id).where(await library_predicate(db_session)))
        ).scalars()
    )
    assert parked.id in in_library
    assert unprocessed.id not in in_library
    # ...and a completed run would mark the unprocessed one ready although it never ran.
    assert await terminal_paper_status(db_session, unprocessed) is PaperStatus.READY

    selected = {paper.id for paper in await stale_embedding_papers(db_session)}
    assert parked.id in selected
    assert unprocessed.id not in selected


async def test_backfill_reuses_a_parked_needs_pdf_item(db_session: AsyncSession) -> None:
    """Like the labelling backfill: a parked needs_pdf item is reused (reactivated with the embed
    sub-step), not skipped; a queued item still makes the paper skip."""
    parked_paper = await make_paper(
        db_session,
        title="Parked, waiting for a PDF",
        abstract="About attention, parked.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    queued_paper = await make_paper(
        db_session,
        title="Already queued",
        abstract="About attention, queued.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    for paper, state in (
        (parked_paper, QueueItemState.PARKED),
        (queued_paper, QueueItemState.QUEUED),
    ):
        db_session.add(
            QueueItem(
                id=uuid.uuid4(),
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                state=state,
                priority=100,
                depth=0,
            )
        )
    await db_session.flush()

    papers = [parked_paper, queued_paper]
    paper_ids = [paper.id for paper in papers]
    assert await enqueue_embedding_backfill(db_session, papers, enqueued_by=None) == 1
    await db_session.flush()

    all_items = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id.in_(paper_ids))))
        .scalars()
        .all()
    )
    items = {item.paper_id: item for item in all_items}
    reused = items[parked_paper.id]
    assert reused.state is QueueItemState.QUEUED
    assert reused.analysis_substeps == [AnalysisSubstepName.EMBED]
    assert items[queued_paper.id].analysis_substeps is None
    # One item per paper: the parked item was reused, not duplicated.
    assert len(all_items) == 2
