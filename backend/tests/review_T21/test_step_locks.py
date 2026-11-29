"""Review (focus 5): row locks held across LLM calls inside the single analyze-step transaction.

The runner opens ONE transaction per step around ``AnalyzeStep.run`` (contracts.pipeline). Once
an earlier sub-step has flushed a write, later sub-steps' LLM calls run while holding that row
lock. ``summarize`` used to flush ``UPDATE papers SET embedding = NULL`` when re-summarizing an
already-embedded paper, so the ``papers`` row itself was write-locked for the whole
classify_citations / extract_artifacts / embed phase — potentially minutes with provider
retries, and with no ``lock_timeout`` configured (``core/db.py`` sets none), so any concurrent
writer of that paper (API PATCH, runner reclaim transitions) blocks until the step commits.

This test reproduces it with its own connections (no shared fixture state, nothing committed
that outlives the test): after ``ClassifyTypeSubstep.run`` + ``SummarizeSubstep.run`` inside the
still-open step transaction, a second connection cannot take a *write* lock on the committed
``papers`` row.

Note on the probe: inserting analysis rows (``summaries``, ``paper_classifications``, ...) takes
the FK ``FOR KEY SHARE`` (RowShareLock) on the referenced ``papers`` row — unavoidable for any
implementation that writes its outputs, and compatible with concurrent ``UPDATE papers``. So the
probe uses ``FOR NO KEY UPDATE`` (exactly what a concurrent ``UPDATE papers SET ...`` takes):
it is blocked only if the step itself wrote the ``papers`` row (``FOR NO KEY UPDATE``/``FOR
UPDATE`` held), and succeeds when only the FK key-share is held. The test additionally asserts
via ``pg_locks`` that the step transaction holds no row lock stronger than ``RowShareLock`` on
``papers``.
"""

import time
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import ClassificationSource, PaperStatus, SectionKind
from paperz.contracts.fakes import RecordingPublisher
from paperz.core.settings import Settings
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperClassification, PaperSection, PaperText, PaperType
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.classify_type import ClassifyTypeSubstep
from paperz.pipeline.steps.analyze.summarize import SummarizeSubstep
from tests.test_steps_analyze import PROMPTS, make_llm, make_reader

pytestmark = pytest.mark.db


@pytest.mark.db
async def test_papers_row_lock_not_held_after_summarize_write(settings: Settings) -> None:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    paper_id: uuid.UUID | None = None
    try:
        # 1. Seed a committed, already-analyzed paper (embedding set) so the step transaction
        #    below is a realistic re-analyze and the row is visible to other connections.
        async with sm.begin() as seed_session:
            await ensure_defaults(seed_session)
            paper = Paper(
                title="Re-analyzed paper",
                doi=f"10.5555/lock-{uuid.uuid4().hex[:8]}",
                abstract="We study a thing.",
                status=PaperStatus.ANALYZING,
                embedding=[0.0] * 1024,
                embedding_model="mistral/mistral-embed",
            )
            seed_session.add(paper)
            await seed_session.flush()
            seed_session.add(PaperText(paper_id=paper.id, tei_storage_key="tei/x.xml"))
            for ordinal, (kind, heading, body) in enumerate(
                [
                    (SectionKind.ABSTRACT, "Abstract", "We study a thing."),
                    (SectionKind.INTRO, "1 Introduction", "Prior work did Y."),
                    (SectionKind.METHODS, "2 Methods", "X works by ..."),
                    (SectionKind.CONCLUSION, "4 Conclusion", "We proposed X."),
                ]
            ):
                seed_session.add(
                    PaperSection(
                        paper_id=paper.id, ordinal=ordinal, kind=kind, heading=heading, text=body
                    )
                )
            method = (
                await seed_session.execute(
                    select(PaperType).where(PaperType.key == "method", PaperType.active.is_(True))
                )
            ).scalar_one()
            seed_session.add(
                PaperClassification(
                    paper_id=paper.id,
                    primary_type_id=method.id,
                    source=ClassificationSource.LLM,
                    model="mistral/mistral-large-4",
                    prompt_version="classify_type@v1",
                    paper_type_version=1,
                )
            )
            paper_id = paper.id

        # 2. The "step transaction": run classify_type then summarize inside one open
        #    transaction (as the runner does). summarize flushes UPDATE papers (embedding=NULL).
        async with engine.connect() as step_conn:
            step_tx = await step_conn.begin()
            step_session = AsyncSession(bind=step_conn, join_transaction_mode="create_savepoint")
            llm = make_llm()
            ctx = AnalysisContext(
                paper_id=paper_id,
                queue_item_id=uuid.uuid4(),
                session=step_session,
                llm=llm,
                publish=RecordingPublisher(),
            )
            await ClassifyTypeSubstep(prompts=PROMPTS, settings_reader=make_reader()).run(ctx)
            await SummarizeSubstep(prompts=PROMPTS, settings_reader=make_reader()).run(ctx)
            await step_session.flush()

            # 3. A second connection (another API request / runner transition) takes a write
            #    lock on the row the way a concurrent ``UPDATE papers`` does (FOR NO KEY
            #    UPDATE), with a 500 ms lock timeout so the test cannot hang. This is blocked
            #    only if the step transaction itself wrote the ``papers`` row.
            async with engine.connect() as probe_conn:
                await probe_conn.execute(text("SET LOCAL lock_timeout = '500ms'"))
                started = time.monotonic()
                locked = True
                error: str | None = None
                try:
                    await probe_conn.execute(
                        text("SELECT id FROM papers WHERE id = :p FOR NO KEY UPDATE"),
                        {"p": str(paper_id)},
                    )
                except Exception as exc:
                    locked = False
                    error = f"{type(exc).__name__}: {exc}"
                elapsed = time.monotonic() - started
                await probe_conn.rollback()

            # 3b. The step transaction must hold no row lock stronger than the FK
            #     RowShareLock on ``papers`` (i.e. it never wrote the papers row itself).
            modes = (
                (
                    await step_session.execute(
                        text(
                            "SELECT DISTINCT mode FROM pg_locks "
                            "WHERE relation = 'papers'::regclass AND locktype = 'tuple' "
                            "AND pid = pg_backend_pid()"
                        )
                    )
                )
                .scalars()
                .all()
            )

            await step_tx.rollback()  # releases the row locks

        assert set(modes) <= {"RowShareLock"}, (
            f"the step transaction holds row locks {modes} on papers: it must never write the "
            "papers row before the last sub-step's LLM call (only the FK key-share from "
            "inserting analysis rows is allowed)"
        )
        assert locked, (
            f"the papers row stayed write-locked for {elapsed:.2f}s after the sub-steps' writes "
            f"({error}): the analyze step's later sub-steps (classify_citations batches, "
            "extract_artifacts, embed) run their LLM calls while holding it, so concurrent "
            "writers of the paper block until the step commits (no lock_timeout is configured)"
        )
    finally:
        # 4. Remove the committed seed rows so this review test leaves no trace in the shared
        #    per-worktree test database.
        if paper_id is not None:
            async with sm.begin() as cleanup:
                await cleanup.execute(
                    text("DELETE FROM paper_classifications WHERE paper_id = :p"),
                    {"p": str(paper_id)},
                )
                await cleanup.execute(
                    text("DELETE FROM paper_sections WHERE paper_id = :p"), {"p": str(paper_id)}
                )
                await cleanup.execute(
                    text("DELETE FROM paper_texts WHERE paper_id = :p"), {"p": str(paper_id)}
                )
                await cleanup.execute(
                    text("DELETE FROM papers WHERE id = :p"), {"p": str(paper_id)}
                )
        await engine.dispose()
