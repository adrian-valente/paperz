"""Review test : the ``analyze`` step must NOT hold the ``papers`` row lock across the
``label`` sub-step's LLM call (focus (e): "no papers-row lock held across LLM calls").

Contrast with ``test_hook_lock.py`` (the ``pdf_search`` hook, where the lock IS held). Here the
real :class:`AnalyzeStep` runs on a full-text paper on one connection with a label responder that
blocks until released; a second connection tries ``SELECT ... FOR UPDATE`` on the ``papers`` row
with a 1.5 s statement timeout. Expected: the FOR UPDATE succeeds immediately (no lock) — the
analyze step loads ``papers`` with a plain SELECT and no sub-step before ``embed`` writes it.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from paperz.contracts.domain import (
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
)
from paperz.contracts.fakes import RecordingEnqueuer, RecordingPublisher
from paperz.contracts.labels import LabelCreatedBy
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.contracts.pipeline import StepContext, StepName
from paperz.llm.defaults import ensure_defaults
from paperz.models.labels import Label, LabelPool
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.steps.analyze import AnalyzeStep
from tests.test_abstract_basis_support import LONG_ABSTRACT, classify_responder, summarize_responder
from tests.test_label_substep import PROMPTS, READER, ControlledEmbedLlm, label_responder, vec
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_steps_analyze import seed_parsed

pytestmark = pytest.mark.db


class BlockingLabelLlm(ControlledEmbedLlm):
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


async def test_analyze_step_holds_no_papers_lock_across_the_label_llm_call(
    committed_db: CommittedDB,
) -> None:
    paper = await committed_db.new_paper(
        title="RV-T32 analyze lock probe",
        doi=f"10.5555/rv-t32-alock-{uuid.uuid4().hex[:8]}",
        abstract=LONG_ABSTRACT,
        status=PaperStatus.ANALYZING,
        pdf_status=PdfStatus.FOUND,
    )
    async with committed_db.sm() as session, session.begin():
        await ensure_defaults(session)
        await seed_parsed(session, paper)
        session.add(
            QueueItem(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                state=QueueItemState.RUNNING,
                priority=10,
                depth=0,
                start_step=StepName.ANALYZE,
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
            LlmTask.CLASSIFY_TYPE: classify_responder("method"),
            LlmTask.SUMMARIZE: summarize_responder,
            LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")]),
        }
    )
    analyze = AnalyzeStep(llm=llm, prompts=PROMPTS, settings_reader=READER)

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
            await analyze.run(ctx)

    task = asyncio.create_task(run_step())
    try:
        await asyncio.wait_for(llm.label_started.wait(), timeout=15)
        # The label LLM call is in flight inside the analyze step: try to lock the papers row.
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
        print(f"papers row lock held across the label LLM call in analyze: {locked}")
        assert not locked, "the analyze step holds the papers row lock across the label LLM call"
    finally:
        llm.release.set()
        await asyncio.wait_for(task, timeout=15)
        from sqlalchemy import delete

        async with committed_db.sm() as session, session.begin():
            await session.execute(delete(LabelPool).where(LabelPool.id == pool_id))
