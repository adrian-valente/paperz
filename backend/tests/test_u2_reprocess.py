"""U2 tests: the bulk reprocess filter may include ``needs_pdf`` papers for ``steps=[analyze]``.

``paperz.admin.reprocess.papers_for_filter`` restricts every filter to papers with a PDF by
default; only a reprocess whose steps are exactly ``[analyze]`` also covers parked ``needs_pdf``
papers (the ``analyze`` step classifies them from the title + abstract, and the runner keeps
them parked — see ``pipeline/base.py::terminal_paper_status``), so the user can backfill their
types with a bulk reprocess of ``analyze``. Any other step set keeps the HAS_PDF restriction.
"""

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.reprocess import bulk_reprocess, papers_for_filter
from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.pipeline import StepName
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.schemas.admin import ReprocessFilter
from tests.test_api_s2_support import make_paper

pytestmark = pytest.mark.db


async def _papers(db: AsyncSession) -> tuple[Paper, Paper]:
    with_pdf = await make_paper(db, title="with pdf", pdf_status=PdfStatus.FOUND)
    parked = await make_paper(
        db, title="parked", status=PaperStatus.NEEDS_PDF, pdf_status=PdfStatus.NOT_FOUND
    )
    return with_pdf, parked


async def test_analyze_only_steps_include_needs_pdf_papers(db_session: AsyncSession) -> None:
    with_pdf, parked = await _papers(db_session)

    matched = await papers_for_filter(db_session, ReprocessFilter.ALL, steps=[StepName.ANALYZE])
    assert {p.id for p in matched} == {with_pdf.id, parked.id}

    matched_never = await papers_for_filter(
        db_session, ReprocessFilter.NEVER_ANALYZED, steps=[StepName.ANALYZE]
    )
    assert {p.id for p in matched_never} == {with_pdf.id, parked.id}


async def test_other_step_sets_keep_the_has_pdf_restriction(db_session: AsyncSession) -> None:
    with_pdf, _parked = await _papers(db_session)

    for steps in (None, [StepName.PARSE], [StepName.PDF_SEARCH, StepName.ANALYZE], []):
        matched = await papers_for_filter(db_session, ReprocessFilter.ALL, steps=steps)
        assert {p.id for p in matched} == {with_pdf.id}, steps


async def test_bulk_reprocess_analyze_enqueues_parked_papers_as_analyze_only(
    db_session: AsyncSession,
) -> None:
    with_pdf, parked = await _papers(db_session)

    enqueued = await bulk_reprocess(
        db_session,
        filter_=ReprocessFilter.ALL,
        steps=[StepName.ANALYZE],
        enqueued_by=None,
    )
    assert enqueued == 2
    rows = (
        (
            await db_session.execute(
                select(QueueItem).where(QueueItem.paper_id.in_([with_pdf.id, parked.id]))
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    for row in rows:
        assert row.steps == [StepName.ANALYZE]
        assert row.start_step == StepName.ANALYZE

    # Default (all steps): the parked paper is not enqueued.
    await db_session.execute(delete(QueueItem))
    await db_session.flush()
    enqueued = await bulk_reprocess(
        db_session, filter_=ReprocessFilter.ALL, steps=None, enqueued_by=None
    )
    assert enqueued == 1
