"""Migration 0020 (L1, library model) upgrade/downgrade data rules, tested both ways.

Runs against a throwaway database (created and dropped here, like ``test_migrations.py``):
upgrade to 0019, populate every affected state with raw SQL, then ``upgrade head`` (0020) and
check every rule; ``downgrade 0019`` and check the structure is back; ``upgrade head`` again and
re-check. All alembic runs are subprocesses against the throwaway database.
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.db


async def _admin(settings: Settings, sql: str) -> None:
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    engine = create_async_engine(admin_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            await conn.execution_options(isolation_level="AUTOCOMMIT")
            await conn.execute(text(sql))
    finally:
        await engine.dispose()


async def _alembic(settings: Settings, db_name: str, *args: str) -> None:
    tmp_url = (
        make_url(settings.database_url).set(database=db_name).render_as_string(hide_password=False)
    )
    env = {**os.environ, "PAPERZ_DATABASE_URL": tmp_url}
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "alembic",
        *args,
        cwd=BACKEND_DIR,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{out.decode()}"


class Db:
    """Queries against the throwaway database."""

    def __init__(self, settings: Settings, db_name: str) -> None:
        self.url = (
            make_url(settings.database_url)
            .set(database=db_name)
            .render_as_string(hide_password=False)
        )

    async def scalar(self, sql: str, params: dict[str, object] | None = None) -> object:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(text(sql), params or {})).scalar_one()
        finally:
            await engine.dispose()

    async def rows(
        self, sql: str, params: dict[str, object] | None = None
    ) -> list[tuple[Any, ...]]:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return list((await conn.execute(text(sql), params or {})).all())
        finally:
            await engine.dispose()

    async def exec(self, sql: str, params: dict[str, object] | None = None) -> None:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(sql), params or {})
        finally:
            await engine.dispose()


#: Raw-SQL fixture at 0019: one row per affected state. The ``step_name``/``paper_status`` enum
#: values differ between an old database (``explore``/``exploring``) and a fresh one created by
#: 0002 from the live contracts (``references``/``fetching_references``); the seed uses whichever
#: exists, and 0020's assertions expect ``references``/``fetching_references`` either way.
_SEED_SQL = """
INSERT INTO papers (id, title, is_seed, min_depth, status, pdf_status, last_completed_step)
VALUES
  ('11111111-1111-4111-8111-111111111111', 'library seed', true, 0, 'ready', 'found',
   'explore'),
  ('22222222-2222-4222-8222-222222222222', 'queued library paper', true, 0, 'queued',
   'unknown', NULL),
  ('33333333-3333-4333-8333-333333333333', 'reference stub', false, 2, 'queued',
   'unknown', NULL),
  ('44444444-4444-4444-8444-444444444444', 'reference with open item', false, 1, 'queued',
   'unknown', NULL),
  ('55555555-5555-4555-8555-555555555555', 'reference parked', false, 1, 'needs_pdf',
   'not_found', 'pdf_search'),
  ('66666666-6666-4666-8666-666666666666', 'exploring paper', false, 1, 'exploring',
   'unknown', 'analyze'),
  ('77777777-7777-4777-8777-777777777777', 'reprocess queued', true, 0, 'queued', 'found',
   'analyze'),
  ('88888888-8888-4888-8888-888888888888', 'reference with failed item', false, 1, 'queued',
   'unknown', NULL),
  ('99999999-9999-4999-8999-999999999999', 'library paper with failed item', true, 0, 'failed',
   'not_found', 'pdf_search');

INSERT INTO exploration_runs (id, seed_paper_id, max_depth, state, counts)
VALUES
  ('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', '11111111-1111-4111-8111-111111111111', 1, 'active',
   '{}');

INSERT INTO queue_items
  (id, paper_id, kind, priority, depth, exploration_run_id, state, current_step, start_step)
VALUES
  ('bbbbbbbb-0000-4000-8000-000000000001', '22222222-2222-4222-8222-222222222222', 'process',
   100, 0, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'queued', NULL, NULL),
  ('bbbbbbbb-0000-4000-8000-000000000002', '44444444-4444-4444-8444-444444444444', 'process',
   40, 1, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'queued', NULL, NULL),
  ('bbbbbbbb-0000-4000-8000-000000000003', '55555555-5555-4555-8555-555555555555', 'process',
   40, 1, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'parked', NULL, NULL),
  ('bbbbbbbb-0000-4000-8000-000000000004', '88888888-8888-4888-8888-888888888888', 'process',
   40, 1, 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa', 'failed', NULL, NULL),
  ('bbbbbbbb-0000-4000-8000-000000000005', '99999999-9999-4999-8999-999999999999', 'process',
   100, 0, NULL, 'failed', NULL, NULL);

INSERT INTO step_timings (paper_id, step, duration_ms)
VALUES ('11111111-1111-4111-8111-111111111111', 'explore', 12);
"""


@pytest.mark.db
async def test_migration_0020_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_l1_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0019")
        step_value = await db.scalar(
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid "
            "WHERE t.typname = 'step_name' AND e.enumlabel = 'explore') "
            "THEN 'explore' ELSE 'references' END"
        )
        status_value = await db.scalar(
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM pg_enum e JOIN pg_type t ON t.oid=e.enumtypid "
            "WHERE t.typname = 'paper_status' AND e.enumlabel = 'exploring') "
            "THEN 'exploring' ELSE 'fetching_references' END"
        )
        seed_sql = _SEED_SQL.replace("'explore'", f"'{step_value}'").replace(
            "'exploring'", f"'{status_value}'"
        )
        for statement in seed_sql.split(";"):
            if statement.strip():
                await db.exec(statement)

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")

        # 1: is_seed -> in_library, metadata_fetched_at, min_depth dropped
        assert (
            await db.scalar(
                "SELECT in_library FROM papers WHERE id = '11111111-1111-4111-8111-111111111111'"
            )
            is True
        )
        assert (
            await db.scalar(
                "SELECT in_library FROM papers WHERE id = '33333333-3333-4333-8333-333333333333'"
            )
            is False
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name IN ('is_seed', 'min_depth')"
            )
            == 0
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name = 'metadata_fetched_at'"
            )
            == 1
        )
        # metadata_fetched_at set for papers that went through resolve (last_completed_step set
        # or a status past the queue/resolve stages), NULL for plain queued stubs
        fetched = {
            str(pid): bool(fetched_at)
            for pid, fetched_at in await db.rows(
                "SELECT id, metadata_fetched_at IS NOT NULL FROM papers"
            )
        }
        assert fetched["11111111-1111-4111-8111-111111111111"] is True  # ready + last step
        assert fetched["33333333-3333-4333-8333-333333333333"] is False  # queued stub
        assert fetched["44444444-4444-4444-8444-444444444444"] is False  # queued, no step
        assert fetched["55555555-5555-4555-8555-555555555555"] is True  # needs_pdf
        assert fetched["66666666-6666-4666-8666-666666666666"] is True  # was exploring
        assert fetched["77777777-7777-4777-8777-777777777777"] is True  # last_completed_step set
        assert fetched["22222222-2222-4222-8222-222222222222"] is False  # queued library paper
        assert fetched["88888888-8888-4888-8888-888888888888"] is False  # queued stub
        assert fetched["99999999-9999-4999-8999-999999999999"] is True  # failed after resolve

        # 2: open items of non-library papers cancelled with a reason
        item_states = {
            str(item_id): (state, error)
            for item_id, state, error in await db.rows(
                "SELECT id, state, last_error FROM queue_items"
            )
        }
        assert item_states["bbbbbbbb-0000-4000-8000-000000000001"][0] == "queued"  # library paper
        assert item_states["bbbbbbbb-0000-4000-8000-000000000002"][0] == "cancelled"
        assert item_states["bbbbbbbb-0000-4000-8000-000000000003"][0] == "cancelled"
        # ``failed`` items of references are open too: cancelled, while a library paper's
        # ``failed`` item is left alone.
        assert item_states["bbbbbbbb-0000-4000-8000-000000000004"][0] == "cancelled"
        assert "not in the library" in (
            item_states["bbbbbbbb-0000-4000-8000-000000000004"][1] or ""
        )
        assert item_states["bbbbbbbb-0000-4000-8000-000000000005"][0] == "failed"
        assert "not in the library" in (
            item_states["bbbbbbbb-0000-4000-8000-000000000002"][1] or ""
        )

        # 3: enum renames + the added value
        assert (
            await db.scalar(
                "SELECT status FROM papers WHERE id = '66666666-6666-4666-8666-666666666666'"
            )
            == "fetching_references"
        )
        assert (
            await db.scalar(
                "SELECT step FROM step_timings "
                "WHERE paper_id = '11111111-1111-4111-8111-111111111111'"
            )
            == "references"
        )
        assert (
            await db.scalar(
                "SELECT last_completed_step FROM papers "
                "WHERE id = '11111111-1111-4111-8111-111111111111'"
            )
            == "references"
        )
        enum_values = [
            v
            for (v,) in await db.rows(
                "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'paper_status' ORDER BY e.enumsortorder"
            )
        ]
        assert "unprocessed" in enum_values
        assert "fetching_references" in enum_values
        assert "exploring" not in enum_values
        # The added value sorts first, exactly as on a fresh database built from the live
        # contracts (0020 adds it ``BEFORE 'queued'``).
        assert enum_values[0] == "unprocessed"

        # 4: out-of-library queued papers with no open item are unprocessed
        statuses = {
            str(pid): status for pid, status in await db.rows("SELECT id, status FROM papers")
        }
        assert statuses["33333333-3333-4333-8333-333333333333"] == "unprocessed"
        assert statuses["44444444-4444-4444-8444-444444444444"] == "unprocessed"
        # its failed item was cancelled in step 2, so it has no open item either
        assert statuses["88888888-8888-4888-8888-888888888888"] == "unprocessed"
        assert statuses["55555555-5555-4555-8555-555555555555"] == "needs_pdf"
        assert statuses["22222222-2222-4222-8222-222222222222"] == "queued"  # library paper
        assert statuses["99999999-9999-4999-8999-999999999999"] == "failed"  # library paper

        # 5: queue columns, exploration_runs, its enum and the settings row are gone
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'queue_items' "
                "AND column_name IN ('depth', 'exploration_run_id')"
            )
            == 0
        )
        assert (
            await db.scalar("SELECT count(*) FROM pg_tables WHERE tablename = 'exploration_runs'")
            == 0
        )
        assert (
            await db.scalar("SELECT count(*) FROM pg_type WHERE typname = 'exploration_run_state'")
            == 0
        )
        assert (
            await db.scalar("SELECT count(*) FROM settings WHERE key = 'exploration.max_depth'")
            == 0
        )
        indexes = await db.rows("SELECT indexname FROM pg_indexes WHERE tablename = 'queue_items'")
        names = {n for (n,) in indexes}
        assert "ix_queue_items_state_priority_enqueued" in names
        assert "ix_queue_items_state_priority_depth_enqueued" not in names
        assert "ix_queue_items_exploration_run_id" not in names

        # ------------------------------------------------------------- downgrade to 0019
        await _alembic(settings, db_name, "downgrade", "0019")
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name IN ('is_seed', 'min_depth')"
            )
            == 2
        )
        assert (
            await db.scalar(
                "SELECT is_seed FROM papers WHERE id = '11111111-1111-4111-8111-111111111111'"
            )
            is True
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name = 'metadata_fetched_at'"
            )
            == 0
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'queue_items' "
                "AND column_name IN ('depth', 'exploration_run_id')"
            )
            == 2
        )
        assert (
            await db.scalar("SELECT count(*) FROM pg_tables WHERE tablename = 'exploration_runs'")
            == 1
        )
        assert (
            await db.scalar("SELECT count(*) FROM pg_type WHERE typname = 'exploration_run_state'")
            == 1
        )
        assert (
            await db.scalar("SELECT count(*) FROM settings WHERE key = 'exploration.max_depth'")
            == 1
        )
        assert (
            await db.scalar(
                "SELECT status FROM papers WHERE id = '66666666-6666-4666-8666-666666666666'"
            )
            == "exploring"
        )
        assert (
            await db.scalar(
                "SELECT step FROM step_timings "
                "WHERE paper_id = '11111111-1111-4111-8111-111111111111'"
            )
            == "explore"
        )
        # best-effort data: out-of-library unprocessed papers go back to queued
        assert (
            await db.scalar(
                "SELECT status FROM papers WHERE id = '33333333-3333-4333-8333-333333333333'"
            )
            == "queued"
        )
        assert (
            await db.scalar(
                "SELECT status FROM papers WHERE id = '88888888-8888-4888-8888-888888888888'"
            )
            == "queued"
        )

        # ------------------------------------------------------------- upgrade again
        await _alembic(settings, db_name, "upgrade", "head")
        assert (
            await db.scalar(
                "SELECT in_library FROM papers WHERE id = '11111111-1111-4111-8111-111111111111'"
            )
            is True
        )
        assert (
            await db.scalar(
                "SELECT status FROM papers WHERE id = '33333333-3333-4333-8333-333333333333'"
            )
            == "unprocessed"
        )
        assert (
            await db.scalar(
                "SELECT state FROM queue_items WHERE id = 'bbbbbbbb-0000-4000-8000-000000000002'"
            )
            == "cancelled"
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'queue_items' "
                "AND column_name IN ('depth', 'exploration_run_id')"
            )
            == 0
        )
    finally:
        await _admin(settings, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
