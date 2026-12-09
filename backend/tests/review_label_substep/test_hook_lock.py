"""Review test : is the ``papers`` row locked across the LABEL LLM call of the
``pdf_search`` ``on_needs_pdf`` hook?

Mechanism under test: on the no-artifact path :func:`find_and_fetch_pdf` sets
``paper.pdf_status = not_found`` *unflushed*; the hook runs under ``session.no_autoflush`` so
queries do not flush it — but the hook's first sub-step (``classify_type``) ends with an explicit
``session.flush``, which flushes **all** dirty objects, including that pending ``UPDATE
papers``. From that moment the step's transaction holds the ``papers`` row lock, and with T32
the hook then makes the ``label_paper`` LLM call (plus possible embeds / ``label_dedup`` calls)
*under that lock* — blocking every other writer of the row (PDF upload, human PATCH, reprocess
enqueue, another step's transition) for the whole LLM call.

The test drives the real :class:`PdfSearchStep` with the real ``_needs_pdf_classifier`` hook on one
connection, with a label responder that blocks until released; a second connection then tries
``SELECT ... FOR UPDATE`` on the ``papers`` row with a 1.5 s statement timeout.

Expected: the FOR UPDATE times out (pgcode 57014) — the lock is held across the label LLM call.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from paperz.contracts.domain import LlmTask, PaperStatus, PdfStatus, QueueItemKind, QueueItemState
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.labels import LabelCreatedBy
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.contracts.pipeline import StepContext, StepName
from paperz.core.settings import Settings
from paperz.models.labels import Label, LabelPool
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.steps import _needs_pdf_classifier
from paperz.pipeline.steps.pdf_search import PdfSearchStep
from tests.test_abstract_basis_support import classify_responder
from tests.test_label_substep import PROMPTS, READER, ControlledEmbedLlm, label_responder, vec
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db


class BlockingLabelLlm(ControlledEmbedLlm):
    """A fake LLM whose ``label_paper`` call blocks until released (standing in for a real
    provider call)."""

    def __init__(self, responders: dict[LlmTask, Any]) -> None:
        super().__init__(responders)
        self.label_started = asyncio.Event()
        self.release = asyncio.Event()

    async def complete_structured(
        self,
        *,
        task: LlmTask,
        messages: Any,
        output_model: Any,
        prompt_version: str,
        paper_id: Any = None,
        label_id: Any = None,
    ) -> Any:
        if task is LlmTask.LABEL_PAPER:
            self.label_started.set()
            await self.release.wait()
        return await super().complete_structured(
            task=task,
            messages=messages,
            output_model=output_model,
            prompt_version=prompt_version,
            paper_id=paper_id,
            label_id=label_id,
        )


async def test_papers_row_locked_across_the_label_llm_call_of_the_needs_pdf_hook(
    committed_db: CommittedDB, settings: Settings
) -> None:
    paper = await committed_db.new_paper(
        title="RV-T32 hook lock probe",
        doi=f"10.5555/rv-t32-lock-{uuid.uuid4().hex[:8]}",
        abstract="x " * 80,
        status=PaperStatus.PDF_SEARCH,
        pdf_status=PdfStatus.UNKNOWN,
    )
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
        pool = LabelPool(name=f"Topics {uuid.uuid4().hex[:6]}", description="d")
        session.add(pool)
        await session.flush()
        pool_id = pool.id
        session.add(
            Label(
                pool_id=pool.id,
                name="GNNs",
                description="d",
                embedding=vec(1.0),
                embedding_model=DEFAULT_EMBED_MODEL,
                created_by=LabelCreatedBy.USER,
            )
        )

    llm = BlockingLabelLlm(
        {
            LlmTask.CLASSIFY_TYPE: classify_responder("opinion"),
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    hook = _needs_pdf_classifier(llm, PROMPTS, READER)
    step = PdfSearchStep(
        pdf_candidates=FakePdfCandidateProvider({}),
        blob_store=InMemoryBlobStore(),
        settings=settings,
        on_needs_pdf=hook,
    )

    async def run_step() -> None:
        async with committed_db.sm() as session, session.begin():
            ctx = StepContext(
                paper_id=paper.id,
                queue_item_id=item_id,
                kind=QueueItemKind.PROCESS,
                depth=0,
                exploration_run_id=None,
                session=session,
                enqueue=RecordingEnqueuer(),
                publish=RecordingPublisher(),
            )
            await step.run(ctx)

    task = asyncio.create_task(run_step())
    try:
        await asyncio.wait_for(llm.label_started.wait(), timeout=15)
        # The label LLM call is now in flight inside the hook. Try to lock the papers row from a
        # second connection with a 1.5 s statement timeout.
        async with committed_db.sm() as session_b, session_b.begin():
            await session_b.execute(text("SET LOCAL statement_timeout = '1500ms'"))
            try:
                await session_b.execute(select(Paper).where(Paper.id == paper.id).with_for_update())
            except DBAPIError as exc:
                assert "57014" in str(exc) or "statement timeout" in str(exc), (
                    f"unexpected error: {exc}"
                )
                locked = True
            else:
                locked = False
        print(f"papers row lock held across the label LLM call: {locked}")
        assert not locked, (
            "the papers row is locked across the label_paper LLM call of the on_needs_pdf hook: "
            "classify_type's explicit session.flush() flushes the pending paper.pdf_status "
            "write, and the hook then makes the label LLM call under that row lock"
        )
    finally:
        llm.release.set()
        await asyncio.wait_for(task, timeout=15)
        # The pool was created in a committed transaction: remove it again (the fixture only
        # cleans up papers/queue items).
        from sqlalchemy import delete

        async with committed_db.sm() as session, session.begin():
            await session.execute(delete(LabelPool).where(LabelPool.id == pool_id))
