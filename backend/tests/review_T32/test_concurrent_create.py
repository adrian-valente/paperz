"""Review test (T32): concurrent label creation by two workers on TWO REAL connections.

The task's own concurrency test simulates the race inside one transaction. This test runs the
``ON CONFLICT DO NOTHING`` path for real: worker A inserts the label in an open transaction,
worker B (its own connection) calls :func:`paperz.labels.dedup.create_label` with the same
normalized name and blocks on A's uncommitted unique-index entry; when A commits, B's insert is
skipped and the re-select must return A's row (``created=False``), with no IntegrityError.
"""

import asyncio
import uuid

import pytest
from sqlalchemy import delete, select, text

from paperz.contracts.labels import LabelCreatedBy
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.labels.dedup import create_label
from paperz.models.labels import Label, LabelPool
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export
from tests.test_t32_label_substep import vec

pytestmark = pytest.mark.db


async def _wait_for_blocked_insert(db: CommittedDB, timeout_s: float = 10.0) -> bool:
    """Poll ``pg_stat_activity`` until some other backend is blocked on a lock while running an
    INSERT into ``labels`` (worker B's speculative ON CONFLICT wait)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while loop.time() < deadline:
        async with db.sm() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT 1 FROM pg_stat_activity "
                        "WHERE datname = current_database() "
                        "AND wait_event_type = 'Lock' "
                        "AND position('insert into labels' in lower(query)) > 0"
                    )
                )
            ).all()
            if rows:
                return True
        await asyncio.sleep(0.05)
    return False


async def test_create_label_conflict_across_two_real_transactions(
    committed_db: CommittedDB,
) -> None:
    paper = await committed_db.new_paper(
        title="Concurrent label probe",
        doi=f"10.5555/rv-t32-cc-{uuid.uuid4().hex[:8]}",
        abstract="x " * 80,
    )
    sm = committed_db.sm
    async with sm() as session, session.begin():
        pool = LabelPool(name=f"Topics {uuid.uuid4().hex[:6]}", description="d")
        session.add(pool)
        await session.flush()
        pool_id = pool.id
    try:
        # Worker A: open transaction, insert the label (uncommitted).
        session_a = sm()
        await session_a.begin()
        pool_a = (
            await session_a.execute(select(LabelPool).where(LabelPool.id == pool_id))
        ).scalar_one()
        row_a, created_a = await create_label(
            session_a,
            pool=pool_a,
            name="Diffusion Models",
            description="winner",
            embedding=vec(1.0),
            embedding_model=DEFAULT_EMBED_MODEL,
            created_from_paper_id=paper.id,
        )
        assert created_a is True
        row_a_id = row_a.id

        # Worker B on its own connection: same normalized name (different case/whitespace).
        async def worker_b() -> tuple[uuid.UUID, bool, str]:
            session_b = sm()
            await session_b.begin()
            try:
                pool_b = (
                    await session_b.execute(select(LabelPool).where(LabelPool.id == pool_id))
                ).scalar_one()
                row_b, created_b = await create_label(
                    session_b,
                    pool=pool_b,
                    name="diffusion   models",
                    description="loser",
                    embedding=vec(0.0),
                    embedding_model=DEFAULT_EMBED_MODEL,
                    created_from_paper_id=None,
                )
                out = (row_b.id, created_b, row_b.description or "")
                await session_b.commit()
                return out
            finally:
                await session_b.close()

        task = asyncio.create_task(worker_b())
        blocked = await _wait_for_blocked_insert(committed_db)
        assert blocked, "worker B never reached a lock-blocked INSERT into labels"
        await session_a.commit()
        await session_a.close()

        row_b_id, created_b, description_b = await asyncio.wait_for(task, timeout=15.0)
        assert created_b is False, "the conflicting insert was not skipped (ON CONFLICT missed)"
        assert row_b_id == row_a_id, "the loser did not reuse the winner's row"
        assert description_b == "winner", "the loser overwrote the winner's row"

        async with sm() as session, session.begin():
            labels = (
                (await session.execute(select(Label).where(Label.pool_id == pool_id)))
                .scalars()
                .all()
            )
            assert len(labels) == 1
            assert labels[0].created_by is LabelCreatedBy.LLM
    finally:
        async with sm() as session, session.begin():
            await session.execute(delete(LabelPool).where(LabelPool.id == pool_id))
