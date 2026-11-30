"""Review test (U2): the ``pdf_search`` hook runs while the step's transaction already holds the
``papers`` row lock.

The HANDOFF claims the hook "runs before the status flip, so no ``papers`` row lock is held across
its LLM call". That is only half true: :func:`paperz.pipeline.pdf_fetch.find_and_fetch_pdf` sets
``paper.pdf_status = SEARCHING`` and then ``NOT_FOUND`` and **flushes** both updates *before*
``PdfSearchStep.run`` reaches the hook. The flushed ``UPDATE papers`` takes the row lock, and the
step's transaction (which owns the hook's LLM call) does not commit until the step returns — so the
``papers`` row IS locked for the whole LLM call of the ``on_needs_pdf`` hook.

Consequence: while the hook's LLM call is in flight (tens of seconds for a real provider), any
other transaction that writes the same ``papers`` row — a PDF upload
(``attach_uploaded_pdf``), a reprocess enqueue (``RESET_PROGRESS_SQL``), a human type override
(``PATCH /papers/{id}``), another step's transition — blocks on that row lock.

This test proves the lock with two real connections: connection A runs ``PdfSearchStep.run`` with a
hook that blocks until released (standing in for the LLM call); connection B tries
``SELECT ... FOR UPDATE`` on the same ``papers`` row with a 1.5 s statement timeout.

Expected: FAIL against the current implementation (B's ``FOR UPDATE`` times out, pgcode 57014,
proving the lock is held across the hook).
"""

import asyncio

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, QueueItemState
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.pipeline import StepContext, StepName
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db


async def test_papers_row_is_locked_across_the_needs_pdf_hook(
    committed_db: CommittedDB, settings: Settings
) -> None:
    paper = await committed_db.new_paper(
        title="RV-U2 lock probe paper",
        doi="10.5555/rv-u2-lock",
        abstract="x " * 80,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.UNKNOWN,
    )
    # A queue item for the step's parking transition (deleted again by the fixture cleanup).
    from datetime import UTC, datetime

    async with committed_db.sm() as session, session.begin():
        session.add(
            QueueItem(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                state=QueueItemState.RUNNING,
                priority=10,
                depth=0,
                start_step=StepName.RESOLVE,
                attempts=0,
                enqueued_at=datetime.now(UTC),
            )
        )
        item_id = (
            (await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id)))
            .scalar_one()
            .id
        )

    hook_entered = asyncio.Event()
    release_hook = asyncio.Event()

    async def blocking_hook(ctx: StepContext) -> None:
        # Stands in for the LLM call of the abstract-basis classification: the step's
        # transaction stays open (holding its flushed writes) for the whole "call".
        hook_entered.set()
        await release_hook.wait()

    step = PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider({}),  # no OA copy anywhere -> parks
        blob_store=InMemoryBlobStore(),
        settings=settings,
        on_needs_pdf=blocking_hook,
    )

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        # Connection A: the step's transaction (rolled back at the end, paper row stays committed).
        async with engine.connect() as conn_a:
            txn_a = await conn_a.begin()
            session_a = AsyncSession(bind=conn_a, join_transaction_mode="create_savepoint")
            ctx = StepContext(
                paper_id=paper.id,
                queue_item_id=item_id,
                kind=QueueItemKind.PROCESS,
                depth=0,
                exploration_run_id=None,
                session=session_a,
                enqueue=RecordingEnqueuer(),
                publish=RecordingPublisher(),
            )
            task = asyncio.create_task(step.run(ctx))
            await asyncio.wait_for(hook_entered.wait(), timeout=10)

            # Connection B: any concurrent writer of the same papers row must NOT block here.
            # The step's transaction already flushed ``UPDATE papers`` (pdf_status) before the
            # hook, so if that row lock is held across the hook, this FOR UPDATE cannot complete
            # within the timeout.
            async with engine.connect() as conn_b:
                await conn_b.exec_driver_sql("SET statement_timeout = '8000ms'")
                try:
                    await asyncio.wait_for(
                        conn_b.execute(
                            select(Paper.id).where(Paper.id == paper.id).with_for_update()
                        ),
                        timeout=3.0,
                    )
                except Exception as exc:
                    pytest.fail(
                        "the papers row is locked while the on_needs_pdf hook runs "
                        "(find_and_fetch_pdf flushed pdf_status before the hook): a concurrent "
                        f"writer blocked/failed with {exc!r} — the row lock is held across the "
                        "hook's LLM call"
                    )

            release_hook.set()
            result = await asyncio.wait_for(task, timeout=10)
            assert result.outcome == "park"  # parking itself still works
            await session_a.close()
            await txn_a.rollback()
    finally:
        await engine.dispose()
