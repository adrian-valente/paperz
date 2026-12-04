"""Sprint 4 integration (live-data rehearsal): the embedding backfill covers only papers that went
through the pipeline.

The live library lists ~300 depth-1 references that were created but never processed (status
``queued``, no queue item, ``pdf_status`` unknown). A backfill reprocess item completing on such a
paper gives it a terminal status: ``ready`` when the PDF status is not ``not_found``, without the
paper ever being resolved or searched for a PDF. So the backfill selects ``ready`` and
``needs_pdf`` papers only.
"""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.models.papers import Paper
from paperz.pipeline.base import terminal_paper_status
from paperz.search.backfill import stale_embedding_papers
from paperz.search.scope import library_predicate
from tests.test_t44_support import make_paper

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

    # Both are in the Library scope (the unprocessed one is within the exploration depth)...
    in_library = set(
        (
            await db_session.execute(select(Paper.id).where(await library_predicate(db_session)))
        ).scalars()
    )
    assert {unprocessed.id, parked.id} <= in_library
    # ...and a completed run would mark the unprocessed one ready although it never ran.
    assert await terminal_paper_status(db_session, unprocessed) is PaperStatus.READY

    selected = {paper.id for paper in await stale_embedding_papers(db_session)}
    assert parked.id in selected
    assert unprocessed.id not in selected
