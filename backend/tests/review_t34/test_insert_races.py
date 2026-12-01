"""Review findings: insert races on the page row and the run row (real connections, real commits).

``store.lock_page`` does SELECT ... FOR UPDATE, then INSERT when no row exists, then re-selects.
Under READ COMMITTED, two concurrent transactions that both miss the row both INSERT: the second
blocks on the first's uncommitted unique index entry and then fails with a unique violation when
the first commits — instead of waiting for the row and proceeding. The same pattern is in
``ReviewEngine.run_manual_run``'s defensive re-creation of the ``review_build_runs`` row: the API
defers the job on a separate connection BEFORE committing the run row, so the worker can pick the
job up while the API's insert is still uncommitted -> IntegrityError -> the procrastinate task
fails (default: no retry) -> the manual rebuild is silently lost.

These tests reproduce both on two real connections (the advisory/unique semantics only exist
across connections). Everything committed here is deleted again in the fixture's teardown, because
real commits persist in the per-worktree test database.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import PaperStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource, ReviewBuildMode, ReviewTrigger
from paperz.core.settings import Settings
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Paper
from paperz.models.reviews import ReviewBuildRun, ReviewPage, ReviewPageRevision
from paperz.models.users import User
from paperz.reviews import service
from paperz.reviews.engine import ReviewEngine
from tests.test_t34_support import default_llm, review_prompts

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)


class RealDbs:
    """Two extra engines (real connections) plus the ids this test committed (for cleanup)."""

    def __init__(self, settings: Settings) -> None:
        self.engines: list[AsyncEngine] = [
            create_async_engine(settings.database_url, poolclass=NullPool) for _ in range(3)
        ]
        self.sms: list[async_sessionmaker[AsyncSession]] = [
            async_sessionmaker(e, expire_on_commit=False) for e in self.engines
        ]
        self.user_id = uuid4()
        self.pool_id = uuid4()
        self.label_id = uuid4()
        self.paper_id = uuid4()

    async def dispose(self) -> None:
        # real commits persist: remove everything this test created (FK order)
        async with self.sms[0].begin() as s:
            await s.execute(
                delete(ReviewPageRevision).where(ReviewPageRevision.label_id == self.label_id)
            )
            await s.execute(delete(ReviewPage).where(ReviewPage.label_id == self.label_id))
            await s.execute(delete(ReviewBuildRun))
            await s.execute(delete(PaperLabel).where(PaperLabel.paper_id == self.paper_id))
            await s.execute(delete(Paper).where(Paper.id == self.paper_id))
            await s.execute(delete(Label).where(Label.id == self.label_id))
            await s.execute(delete(LabelPool).where(LabelPool.id == self.pool_id))
            await s.execute(delete(User).where(User.id == self.user_id))
        for e in self.engines:
            await e.dispose()

    async def commit_setup(self) -> UUID:
        """Commit the label + paper + label row + user (visible to every connection)."""
        async with self.sms[0].begin() as s:
            s.add(
                User(
                    id=self.user_id,
                    email=f"r-{self.user_id}@example.com",
                    password_hash="x",
                    name="R",
                    role="admin",
                )
            )
            s.add(LabelPool(id=self.pool_id, name=f"pool-{self.pool_id}"))
            await s.flush()
            s.add(
                Label(
                    id=self.label_id,
                    pool_id=self.pool_id,
                    name="race-label",
                    created_by=LabelCreatedBy.USER,
                )
            )
            await s.flush()
            s.add(
                Paper(
                    id=self.paper_id,
                    title="Race paper",
                    citation_key="race1",
                    abstract="a",
                    year=2024,
                    status=PaperStatus.READY,
                )
            )
            await s.flush()
            s.add(
                PaperLabel(
                    paper_id=self.paper_id,
                    label_id=self.label_id,
                    source=PaperLabelSource.LLM,
                    rejected=False,
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
        return self.label_id


@pytest.fixture
async def real_dbs(settings: Settings) -> AsyncIterator[RealDbs]:
    dbs = RealDbs(settings)
    try:
        yield dbs
    finally:
        await dbs.dispose()


def _engine(dbs: RealDbs, i: int) -> ReviewEngine:
    return ReviewEngine(dbs.sms[i], llm=default_llm(), prompts=review_prompts(), clock=lambda: NOW)


async def test_concurrent_first_save_does_not_crash_with_unique_violation(
    real_dbs: RealDbs,
) -> None:
    """A page-row insert in flight (another transaction, uncommitted) must not crash a human save
    of a label that has no page yet — the save should wait for the lock and proceed."""
    label_id = await real_dbs.commit_setup()

    # connection 1: an in-flight insert of the page row (uncommitted) — e.g. a build's lock_page
    conn1 = await real_dbs.engines[1].connect()
    tx1 = await conn1.begin()
    s1 = AsyncSession(bind=conn1)
    s1.add(ReviewPage(label_id=label_id, content_md="", updated_at=NOW))
    await s1.flush()

    async def human_save() -> None:
        # connection 2: the API's PUT handler on its own connection
        async with real_dbs.engines[2].begin() as conn2:
            s2 = AsyncSession(bind=conn2)
            await service.save_page(
                s2,
                label_id=label_id,
                content_md="# Human edit",
                base_updated_at=None,
                user_id=real_dbs.user_id,
                now=NOW,
            )

    task = asyncio.create_task(human_save())
    await asyncio.sleep(1.0)  # let connection 2 reach the blocking INSERT
    await tx1.commit()  # connection 1 commits -> connection 2's INSERT hits the unique index
    await conn1.close()

    await asyncio.wait_for(task, 10)  # raises IntegrityError on the current implementation

    async with real_dbs.sms[0]() as s:
        page = await s.get(ReviewPage, label_id)
        assert page is not None
        assert page.content_md == "# Human edit"


async def test_run_manual_run_survives_the_api_row_committing_after_the_defer(
    real_dbs: RealDbs,
) -> None:
    """The API defers the review-build job BEFORE committing the run row; the worker may therefore
    see no run row and try to insert it while the API's insert is uncommitted. That must not raise
    (the job has no retry): the worker should use the row once the API commits."""
    label_id = await real_dbs.commit_setup()
    run_id = uuid4()

    # connection 1 simulates the API request: run row flushed, not yet committed
    conn1 = await real_dbs.engines[1].connect()
    tx1 = await conn1.begin()
    s1 = AsyncSession(bind=conn1)
    s1.add(ReviewBuildRun(id=run_id, trigger=ReviewTrigger.MANUAL, started_at=NOW))
    await s1.flush()

    engine = _engine(real_dbs, 2)
    task = asyncio.create_task(engine.run_manual_run(run_id, label_id, ReviewBuildMode.INCREMENTAL))
    await asyncio.sleep(1.0)  # the worker's defensive INSERT now blocks on the uncommitted row
    await tx1.commit()  # the API commits
    await conn1.close()

    await asyncio.wait_for(task, 15)  # raises IntegrityError on the current implementation

    async with real_dbs.sms[0]() as s:
        run = await s.get(ReviewBuildRun, run_id)
        assert run is not None
        assert run.finished_at is not None
        page = await s.get(ReviewPage, label_id)
        assert page is not None and page.content_md  # the build ran
