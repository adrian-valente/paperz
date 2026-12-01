"""Tests for ``python -m paperz.worker`` (T6): the Procrastinate ``maintenance`` lane is wired
(migration 0005 created its schema, a deferred job runs on it with concurrency 1) and the
worker process exits cleanly (code 0) on SIGTERM after the current step.
"""

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import delete, text

from paperz.core.settings import Settings
from paperz.models.reviews import ReviewBuildRun
from paperz.queue.registry import MAINTENANCE_QUEUE
from paperz.worker import build_procrastinate_app, procrastinate_dsn
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

BACKEND_ROOT = Path(__file__).resolve().parent.parent


async def test_migration_created_the_procrastinate_schema(committed_db: CommittedDB) -> None:
    async with committed_db.sm() as session:
        tables = (
            (
                await session.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_name LIKE 'procrastinate%' ORDER BY 1"
                    )
                )
            )
            .scalars()
            .all()
        )
    assert tables == [
        "procrastinate_events",
        "procrastinate_jobs",
        "procrastinate_periodic_defers",
        "procrastinate_workers",
    ]


async def test_maintenance_lane_runs_a_deferred_job(
    committed_db: CommittedDB, settings: Settings
) -> None:
    """A task deferred to the ``maintenance`` queue is executed by a worker on that queue only,
    with concurrency 1."""
    from procrastinate.worker import Worker

    app = build_procrastinate_app(settings)
    assert "search_path=procrastinate" in procrastinate_dsn(settings.database_url)

    ran: list[str] = []

    @app.task(queue=MAINTENANCE_QUEUE, name="t6-probe")
    async def probe() -> str:
        ran.append("probe")
        return "ok"

    await app.open_async()
    try:
        job_id = await probe.defer_async()
        async with committed_db.sm() as session, session.begin():
            row = (
                await session.execute(
                    text(
                        "SELECT queue_name, status FROM procrastinate.procrastinate_jobs "
                        "WHERE id = :id"
                    ),
                    {"id": job_id},
                )
            ).one()
        assert row.queue_name == MAINTENANCE_QUEUE
        assert row.status == "todo"

        worker = Worker(
            app,
            queues=[MAINTENANCE_QUEUE],
            concurrency=1,
            wait=False,  # return once caught up
            install_signal_handlers=False,
        )
        await worker.run()  # type: ignore[no-untyped-call]
        assert ran == ["probe"]
        async with committed_db.sm() as session:
            status = (
                await session.execute(
                    text("SELECT status FROM procrastinate.procrastinate_jobs WHERE id = :id"),
                    {"id": job_id},
                )
            ).scalar_one()
        assert status == "succeeded"
        # cleanup the job row so the shared test database stays clean (Procrastinate's
        # triggers resolve unqualified table names via the caller's search_path)
        async with committed_db.sm() as session, session.begin():
            await session.execute(text("SET search_path TO procrastinate, public"))
            await session.execute(
                text("DELETE FROM procrastinate.procrastinate_jobs WHERE id = :id"), {"id": job_id}
            )
    finally:
        await app.close_async()


async def test_worker_process_exits_cleanly_on_sigterm(
    committed_db: CommittedDB, settings: Settings
) -> None:
    """``python -m paperz.worker`` starts the dispatcher + procrastinate worker, and on SIGTERM
    exits with code 0 (after the current step; the queue is empty here)."""
    env = dict(os.environ)
    env["PAPERZ_DATABASE_URL"] = settings.database_url
    env["PAPERZ_ENV"] = "test"
    env["PAPERZ_LOG_LEVEL"] = "INFO"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "paperz.worker",
        cwd=BACKEND_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    seen: list[str] = []
    async with committed_db.sm() as session:
        started_at = (await session.execute(text("SELECT now()"))).scalar_one()

    async def wait_until_started() -> None:
        # The worker logs "paperz worker started" only after it installed its SIGTERM handler, so
        # waiting for that line (instead of a fixed sleep) keeps the test reliable under CPU load.
        assert proc.stdout is not None
        while True:
            line = await proc.stdout.readline()
            if not line:
                raise AssertionError("worker exited before it started:\n" + "".join(seen))
            seen.append(line.decode())
            if "paperz worker started" in seen[-1]:
                return

    try:
        await asyncio.wait_for(wait_until_started(), timeout=90)
        assert proc.returncode is None, "worker exited before SIGTERM"
        proc.send_signal(signal.SIGTERM)
        returncode = await asyncio.wait_for(proc.wait(), timeout=30)
        assert returncode == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        output = (await proc.stdout.read()).decode() if proc.stdout else ""
        print("".join(seen) + output)
        # The real worker runs its review-schedule tick at startup; past the nightly hour it
        # starts (and commits) a nightly run. Remove what this test's worker wrote so the
        # committed row cannot leak into later tests that inspect review_build_runs.
        async with committed_db.sm() as session, session.begin():
            await session.execute(
                delete(ReviewBuildRun).where(ReviewBuildRun.started_at >= started_at)
            )
