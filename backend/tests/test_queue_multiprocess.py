"""Multi-process tests for the dispatcher (T6, XL acceptance criteria).

Runs **real OS processes** (``python -m tests.test_queue_mp_child``) against this worktree's test
database with **committed** data, so several dispatcher processes share the queue for real:

- ``test_two_dispatcher_processes_never_exceed_concurrency``: 2 dispatcher processes, 6 items;
  a monitor polls ``count(*) ... state = 'running'`` and must never see more than
  ``queue_state.concurrency`` (1), and every item must end ``done``.
- ``test_killed_dispatcher_mid_step_is_recovered_and_resumed``: SIGKILL a dispatcher while it
  is inside ``pdf_search``; a restarted dispatcher reclaims the stale ``running`` item and
  resumes from ``papers.last_completed_step`` — without consuming a retry attempt.
"""

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import func, select, text

from paperz.contracts.domain import PaperStatus, QueueItemKind, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem, QueueState
from paperz.queue.enqueue import PgEnqueuer
from tests.test_queue_support import CommittedDB, paper_kwargs
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

BACKEND_ROOT = Path(__file__).resolve().parent.parent
CHILD_MODULE = "tests.test_queue_mp_child"


def child_env(settings: Settings) -> dict[str, str]:
    env = dict(os.environ)
    env["PAPERZ_DATABASE_URL"] = settings.database_url
    env["PAPERZ_ENV"] = "test"
    return env


async def spawn_child(settings: Settings, *args: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        CHILD_MODULE,
        *args,
        cwd=BACKEND_ROOT,
        env=child_env(settings),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


async def enqueue_papers(committed_db: CommittedDB, n: int, priority: int = 10) -> list[Paper]:
    papers = [
        await committed_db.new_paper(**paper_kwargs(f"mp-{i}", status=PaperStatus.QUEUED))
        for i in range(n)
    ]
    sm = committed_db.sm
    async with sm() as session, session.begin():
        for i, paper in enumerate(papers):
            await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=priority + i,
                depth=0,
                exploration_run_id=None,
                enqueued_by=None,
            )
    return papers


async def running_count(committed_db: CommittedDB) -> int:
    async with committed_db.sm() as session:
        return (
            await session.execute(
                select(func.count())
                .select_from(QueueItem)
                .where(QueueItem.state == QueueItemState.RUNNING)
            )
        ).scalar_one()


async def item_state(committed_db: CommittedDB, paper_id: UUID) -> QueueItemState:
    async with committed_db.sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == paper_id))
        ).scalar_one()
        return item.state


async def wait_until(
    predicate: Callable[[], Awaitable[bool]], timeout_s: float, sm: object
) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached within timeout")


async def test_two_dispatcher_processes_never_exceed_concurrency(
    committed_db: CommittedDB, settings: Settings, tmp_path: Path
) -> None:
    papers = await enqueue_papers(committed_db, 6)
    sm = committed_db.sm
    async with sm() as session, session.begin():
        await session.execute(
            text("UPDATE queue_state SET paused = false, concurrency = 1 WHERE id = true")
        )

    log1 = tmp_path / "child1.log"
    log2 = tmp_path / "child2.log"
    # The children's lifetime and the monitor budget must absorb full-suite CPU contention
    # (parallel worktrees running their own suites on the shared 4-CPU VM): 25 s was tight
    # enough to flake under load. 120 s proves the same invariant with headroom.
    children = [
        await spawn_child(
            settings,
            "--mode",
            "run-for",
            "--seconds",
            "120",
            "--step-delay",
            "0.3",
            "--log",
            str(log1),
        ),
        await spawn_child(
            settings,
            "--mode",
            "run-for",
            "--seconds",
            "120",
            "--step-delay",
            "0.3",
            "--log",
            str(log2),
        ),
    ]
    try:
        # monitor: the number of running items must never exceed concurrency (1)
        max_running = 0
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            max_running = max(max_running, await running_count(committed_db))
            states = [await item_state(committed_db, p.id) for p in papers]
            if all(st is QueueItemState.DONE for st in states):
                break
            await asyncio.sleep(0.02)
        assert max_running == 1, f"concurrency violated: saw {max_running} running items"

        async def all_done() -> bool:
            states = [await item_state(committed_db, p.id) for p in papers]
            return all(st is QueueItemState.DONE for st in states)

        await wait_until(all_done, 150, sm)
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

    # every paper went through the whole pipeline exactly once, in some child
    lines = (log1.read_text() + log2.read_text()).splitlines()
    per_paper: dict[str, list[str]] = {}
    for line in lines:
        step, paper_id = line.split(":")
        per_paper.setdefault(paper_id, []).append(step)
    assert len(per_paper) == 6
    for paper in papers:
        steps = per_paper.get(str(paper.id), [])
        assert steps == ["resolve", "pdf_search", "parse", "analyze", "explore"], steps
    async with sm() as session:
        for paper in papers:
            row = (await session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
            assert row.status is PaperStatus.READY
            assert row.last_completed_step is StepName.EXPLORE
            item = (
                await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
            ).scalar_one()
            assert item.state is QueueItemState.DONE
            assert item.attempts == 0


async def test_killed_dispatcher_mid_step_is_recovered_and_resumed(
    committed_db: CommittedDB, settings: Settings, tmp_path: Path
) -> None:
    (paper,) = await enqueue_papers(committed_db, 1, priority=100)
    sm = committed_db.sm

    log1 = tmp_path / "killed.log"
    log2 = tmp_path / "restarted.log"
    # child 1: pdf_search blocks for a long time; we SIGKILL it mid-step. The window must be
    # much larger than any parent-side scheduling delay: under full-suite CPU contention the
    # parent event loop can be starved for tens of seconds between observing
    # ``current_step=pdf_search`` and delivering the SIGKILL — with a 30 s window the kill could
    # then land after the step finished and the post-kill asserts flaked (seen once in 4
    # full-suite runs, never in isolation). 300 s makes that race practically impossible while
    # proving exactly the same thing: killed mid-step, resumed from ``resolve``.
    child1 = await spawn_child(
        settings,
        "--mode",
        "run-for",
        "--seconds",
        "600",
        "--step-delay",
        "0.05",
        "--slow-step",
        "pdf_search",
        "--slow-seconds",
        "300",
        "--log",
        str(log1),
    )
    try:

        async def mid_pdf_search() -> bool:
            # The runner commits ``current_step`` before calling the step, so also wait for the
            # step handler's log line: killing in between would leave the line unwritten.
            in_step = (await _current_step(committed_db, paper.id)) == "pdf_search"
            logged = log1.exists() and f"pdf_search:{paper.id}" in log1.read_text()
            return in_step and logged

        await wait_until(mid_pdf_search, 60, sm)
        child1.send_signal(signal.SIGKILL)
        await child1.wait()
        assert child1.returncode == -signal.SIGKILL
        # the item is still running, with a heartbeat from the dead process. The asserts dump
        # the whole queue table on failure, so an interference from another test's committed
        # rows (or a leftover process) is visible in the failure output instead of guessing.
        async with sm() as session:
            item = (
                await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
            ).scalar_one()
            dump = (
                await session.execute(
                    select(
                        QueueItem.id,
                        QueueItem.paper_id,
                        QueueItem.state,
                        QueueItem.current_step,
                        QueueItem.attempts,
                        QueueItem.heartbeat_at,
                        QueueItem.started_at,
                        QueueItem.not_before,
                    )
                )
            ).all()
            qs = (await session.execute(select(QueueState))).scalar_one()
            paper_row = (
                await session.execute(select(Paper).where(Paper.id == paper.id))
            ).scalar_one()
        snapshot = (
            f"item={item.state}/{item.current_step}/attempts={item.attempts} "
            f"last_completed={paper_row.last_completed_step} "
            f"| all_items={dump} | queue_state={qs.paused}/{qs.concurrency}"
        )
        assert item.state is QueueItemState.RUNNING, snapshot
        assert item.current_step is StepName.PDF_SEARCH, snapshot
        assert item.attempts == 0, snapshot
        # resolve committed before the kill
        assert paper_row.last_completed_step is StepName.RESOLVE, snapshot

        # child 2: small stale threshold -> reclaims the stale running item and resumes
        child2 = await spawn_child(
            settings,
            "--mode",
            "run-for",
            "--seconds",
            "300",
            "--step-delay",
            "0.05",
            "--stale",
            "0.3",
            "--log",
            str(log2),
        )

        async def is_done() -> bool:
            return (await item_state(committed_db, paper.id)) is QueueItemState.DONE

        await wait_until(is_done, 120, sm)
        child2.send_signal(signal.SIGTERM)
        await asyncio.wait_for(child2.wait(), timeout=30)
        assert child2.returncode == 0  # clean exit on SIGTERM
    finally:
        if child1.returncode is None:
            child1.kill()
            await child1.wait()

    async with sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
        ).scalar_one()
        row = (await session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    # crash did not consume an attempt, and the pipeline resumed from pdf_search
    assert item.attempts == 0
    assert item.state is QueueItemState.DONE
    assert row.status is PaperStatus.READY
    assert row.last_completed_step is StepName.EXPLORE
    lines1 = log1.read_text().splitlines()
    lines2 = log2.read_text().splitlines()
    assert lines1 == [f"resolve:{paper.id}", f"pdf_search:{paper.id}"]  # killed mid-pdf_search
    # the restarted process re-ran pdf_search (idempotent) and then the remaining steps
    assert lines2 == [
        f"pdf_search:{paper.id}",
        f"parse:{paper.id}",
        f"analyze:{paper.id}",
        f"explore:{paper.id}",
    ]


async def _current_step(committed_db: CommittedDB, paper_id: UUID) -> str | None:
    async with committed_db.sm() as session:
        item = (
            await session.execute(select(QueueItem).where(QueueItem.paper_id == paper_id))
        ).scalar_one()
        return item.current_step.value if item.current_step is not None else None
