"""Review test: the cross-process concurrency cap at ``queue_state.concurrency = 3`` with three
real dispatcher OS processes (the shipped tests only cover concurrency=1 with two processes).

A monitor polls ``count(*) where state = 'running'`` and must never see more than 3; every item
must end ``done`` and every step must have run exactly once per paper (no double-runs).
"""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.queue.enqueue import PgEnqueuer
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

BACKEND_ROOT = Path(__file__).resolve().parent.parent
CHILD_MODULE = "tests.test_queue_mp_child"


async def test_three_processes_never_exceed_concurrency_three(
    committed_db: CommittedDB, settings: Settings, tmp_path: Path
) -> None:
    n_items = 9
    papers = [
        await committed_db.new_paper(**paper_kwargs(f"review-mp3-{i}", status=PaperStatus.QUEUED))
        for i in range(n_items)
    ]
    sm = committed_db.sm
    async with sm() as session, session.begin():
        for i, paper in enumerate(papers):
            await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=10 + i,
                depth=0,
                exploration_run_id=None,
                enqueued_by=None,
            )
        await session.execute(
            text("UPDATE queue_state SET paused = false, concurrency = 3 WHERE id = true")
        )

    env = dict(os.environ)
    env["PAPERZ_DATABASE_URL"] = settings.database_url
    env["PAPERZ_ENV"] = "test"
    logs = [tmp_path / f"child{i}.log" for i in range(3)]
    children = []
    for log in logs:
        children.append(
            await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                CHILD_MODULE,
                "--mode",
                "run-for",
                "--seconds",
                "40",
                "--step-delay",
                "0.2",
                "--log",
                str(log),
                cwd=BACKEND_ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
        )

    async def running_count() -> int:
        async with sm() as session:
            return (
                await session.execute(
                    select(func.count())
                    .select_from(QueueItem)
                    .where(QueueItem.state == QueueItemState.RUNNING)
                )
            ).scalar_one()

    async def states() -> list[QueueItemState]:
        async with sm() as session:
            rows = await session.execute(
                select(QueueItem.state).where(QueueItem.paper_id.in_([p.id for p in papers]))
            )
            return list(rows.scalars().all())

    max_running = 0
    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            max_running = max(max_running, await running_count())
            if all(st is QueueItemState.DONE for st in await states()):
                break
            await asyncio.sleep(0.02)
        assert max_running <= 3, f"concurrency cap violated: saw {max_running} running items"
        st = await states()
        assert all(s is QueueItemState.DONE for s in st), f"not all items done: {st}"
    finally:
        for child in children:
            if child.returncode is None:
                child.send_signal(signal.SIGTERM)
        for child in children:
            try:
                await asyncio.wait_for(child.wait(), timeout=30)
            except TimeoutError:
                child.kill()
                await child.wait()

    # every step ran exactly once per paper across all three processes (no double-runs)
    per_paper: Counter[UUID] = Counter()
    for log in logs:
        for line in log.read_text().splitlines():
            _step, paper_id = line.split(":")
            per_paper[UUID(paper_id)] += 1
    assert set(per_paper) == {p.id for p in papers}
    for paper in papers:
        ran = per_paper[paper.id]
        assert ran == 5, f"paper {paper.id} ran {ran} steps, expected 5"
    async with sm() as session:
        for paper in papers:
            row = (await session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
            assert row.status is PaperStatus.READY
            assert row.last_completed_step is StepName.EXPLORE
