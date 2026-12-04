"""T40 (sprint 4) migration tests (0016): up/down/up on an **empty** database, and on a database
migrated to **0015 then filled with papers, authors and a summary** (simulating the live DB at
0015, ~8.1k papers): after ``upgrade head`` the ``papers.search_tsv`` column is backfilled, the
``annotations`` table, the ``annotation_color`` enum and the triggers exist; after ``downgrade
0015`` all of it is gone; upgrading again works.

Runs alembic in subprocesses against throwaway databases it creates and drops itself (same
pattern as ``test_t29_migration.py``).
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

PAPER_ID = "22222222-2222-4222-8222-222222222222"
USER_ID = "11111111-1111-4111-8111-111111111111"
AUTHOR_ID = "33333333-3333-4333-8333-333333333333"

TRIGGER_NAMES = {
    "trg_papers_search_tsv",
    "trg_paper_authors_search_tsv_ins",
    "trg_paper_authors_search_tsv_upd",
    "trg_paper_authors_search_tsv_del",
    "trg_authors_search_tsv",
    # Deferred constraint trigger (fires at COMMIT; see the migration docstring).
    "trg_summaries_search_tsv",
}

FUNCTION_NAMES = {
    "paper_search_document",
    "papers_set_search_tsv",
    "refresh_papers_search_tsv",
    "authors_search_tsv_row_refresh",
    "summaries_search_tsv_row_refresh",
}


class TempDb:
    """A throwaway database plus alembic/scalar helpers."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.name = f"paperz_t40_mig_{uuid.uuid4().hex[:12]}"
        self.url = url.set(database=self.name).render_as_string(hide_password=False)
        self.env = {**os.environ, "PAPERZ_DATABASE_URL": self.url}

    async def create(self) -> None:
        engine = create_async_engine(self.admin_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text(f'CREATE DATABASE "{self.name}"'))
        finally:
            await engine.dispose()

    async def drop(self) -> None:
        engine = create_async_engine(self.admin_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
        finally:
            await engine.dispose()

    async def alembic(self, *args: str) -> None:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            *args,
            cwd=BACKEND_DIR,
            env=self.env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
        assert proc.returncode == 0, f"alembic {' '.join(args)} failed:\n{out.decode()}"

    async def execute(self, sql: str, params: dict[str, object] | None = None) -> None:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(sql), params or {})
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

    async def scalar(self, sql: str, params: dict[str, object] | None = None) -> Any:
        result = await self.rows(sql, params)
        assert len(result) == 1 and len(result[0]) == 1
        return result[0][0]

    async def trigger_names(self) -> set[str]:
        return {
            str(row[0])
            for row in await self.rows(
                "SELECT tgname FROM pg_trigger WHERE tgname LIKE '%search_tsv%'"
            )
        }

    async def function_names(self) -> set[str]:
        return {
            str(row[0])
            for row in await self.rows(
                "SELECT proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND proname IN "
                "('paper_search_document', 'papers_set_search_tsv', 'refresh_papers_search_tsv', "
                "'authors_search_tsv_row_refresh', 'summaries_search_tsv_row_refresh')"
            )
        }

    async def has_annotations_table(self) -> bool:
        count = await self.scalar(
            "SELECT count(*) FROM pg_tables "
            "WHERE schemaname = 'public' AND tablename = 'annotations'"
        )
        return int(count) == 1

    async def has_search_tsv_column(self) -> bool:
        count = await self.scalar(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'papers' "
            "AND column_name = 'search_tsv'"
        )
        return int(count) == 1

    async def has_search_tsv_index(self) -> bool:
        count = await self.scalar(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname = 'ix_papers_search_tsv'"
        )
        return int(count) == 1

    async def has_annotation_color_type(self) -> bool:
        count = await self.scalar(
            "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typname = 'annotation_color'"
        )
        return int(count) == 1

    async def search_tsv_of(self, paper_id: str) -> str:
        return str(
            await self.scalar("SELECT search_tsv FROM papers WHERE id = :id", {"id": paper_id})
        )


async def _assert_head_state(db: TempDb) -> None:
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0016"
    assert await db.has_annotations_table()
    assert await db.has_search_tsv_column()
    assert await db.has_search_tsv_index()
    assert await db.has_annotation_color_type()
    assert await db.trigger_names() == TRIGGER_NAMES
    assert await db.function_names() == FUNCTION_NAMES
    # The summaries refresh is a deferred constraint trigger (fires at COMMIT).
    assert (
        await db.scalar(
            "SELECT tgdeferrable AND tginitdeferred FROM pg_trigger "
            "WHERE tgname = 'trg_summaries_search_tsv'"
        )
        is True
    )
    # The annotations table's generated tsv column and its GIN index.
    assert (
        await db.scalar(
            "SELECT is_generated FROM information_schema.columns "
            "WHERE table_name = 'annotations' AND column_name = 'tsv'"
        )
        == "ALWAYS"
    )
    assert (
        await db.scalar(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = 'public' "
            "AND indexname = 'ix_annotations_tsv'"
        )
        == 1
    )


async def _assert_0015_state(db: TempDb) -> None:
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0015"
    assert not await db.has_annotations_table()
    assert not await db.has_search_tsv_column()
    assert not await db.has_search_tsv_index()
    assert not await db.has_annotation_color_type()
    assert await db.trigger_names() == set()
    assert await db.function_names() == set()


async def _seed_live_like_data(db: TempDb) -> None:
    """Fill the 0015 database like the live one: a user, papers with authors and a summary."""
    await db.execute(
        "INSERT INTO users (id, email, password_hash, name) "
        f"VALUES ('{USER_ID}', 'ada@example.com', 'x', 'Ada Lovelace')"
    )
    await db.execute(
        "INSERT INTO papers (id, title, abstract, status) "
        f"VALUES ('{PAPER_ID}', 'Attention Is All You Need', "
        f"'We propose the Transformer.', 'ready')"
    )
    await db.execute(f"INSERT INTO authors (id, name) VALUES ('{AUTHOR_ID}', 'Ashish Vaswani')")
    await db.execute(
        "INSERT INTO paper_authors (paper_id, author_id, position) "
        f"VALUES ('{PAPER_ID}', '{AUTHOR_ID}', 0)"
    )
    await db.execute(
        "INSERT INTO summaries (paper_id, version, primary_type_id, content, tldr) "
        "SELECT :pid, 1, id, "
        "'{\"contributions\": [\"self-attention only\"]}', 'A new architecture.' "
        "FROM paper_types WHERE active ORDER BY key LIMIT 1",
        {"pid": PAPER_ID},
    )
    # A second paper without authors or summary (title only).
    await db.execute(
        "INSERT INTO papers (id, title, status) "
        "VALUES ('99999999-9999-4999-8999-999999999999', 'Graph Networks', 'queued')"
    )


@pytest.mark.db
async def test_up_down_up_on_empty_database(settings: Settings) -> None:
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0016")
        await _assert_head_state(db)
        await db.alembic("downgrade", "0015")
        await _assert_0015_state(db)
        await db.alembic("upgrade", "0016")
        await _assert_head_state(db)
    finally:
        await db.drop()


@pytest.mark.db
async def test_upgrade_0015_with_data_backfills_and_downgrade_removes(settings: Settings) -> None:
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0015")
        await _seed_live_like_data(db)
        # At 0015 there is no search_tsv column yet.
        assert not await db.has_search_tsv_column()

        await db.alembic("upgrade", "0016")
        await _assert_head_state(db)
        # The backfill filled every existing row, with the documented weights.
        tsv = await db.search_tsv_of(PAPER_ID)
        assert "'attent':1A" in tsv  # title, weight A
        assert "'vaswani':" in tsv and "B" in tsv.split("'vaswani':")[1][:4]  # authors, B
        assert "'architectur':" in tsv and "B" in tsv.split("'architectur':")[1][:4]  # tldr, B
        assert "'transform':" in tsv and "C" in tsv.split("'transform':")[1][:4]  # abstract, C
        assert "'self-attent':" in tsv and "C" in tsv.split("'self-attent':")[1][:4]
        tsv2 = await db.search_tsv_of("99999999-9999-4999-8999-999999999999")
        assert "'graph':1A" in tsv2 and "'network':2A" in tsv2
        # All rows backfilled, none NULL.
        assert await db.scalar("SELECT count(*) FROM papers WHERE search_tsv IS NULL") == 0

        # Triggers work on the migrated data: a title edit refreshes.
        await db.execute(
            f"UPDATE papers SET title = 'Attention Is All You Really Need' WHERE id = '{PAPER_ID}'"
        )
        tsv = await db.search_tsv_of(PAPER_ID)
        assert "'realli':" in tsv and "A" in tsv.split("'realli':")[1][:4]

        # Downgrade removes everything 0016 created (data at 0015 is untouched).
        await db.alembic("downgrade", "0015")
        await _assert_0015_state(db)
        assert (
            await db.scalar("SELECT title FROM papers WHERE id = :id", {"id": PAPER_ID})
            == "Attention Is All You Really Need"
        )
        # Upgrade again: the backfill runs again (the column was dropped and re-added).
        await db.alembic("upgrade", "0016")
        await _assert_head_state(db)
        tsv = await db.search_tsv_of(PAPER_ID)
        assert "'realli':" in tsv and "'vaswani':" in tsv
    finally:
        await db.drop()


@pytest.mark.db
async def test_downgrade_base_from_head_removes_annotations_everything(
    settings: Settings,
) -> None:
    """Full down to base (as test_schema.py's up/down/up does) also passes through 0016's
    downgrade."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0016")
        await db.alembic("downgrade", "base")
        assert await db.scalar("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'") == 1
        enum_count = await db.scalar(
            "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typtype = 'e'"
        )
        assert enum_count == 0
        await db.alembic("upgrade", "0016")
        await _assert_head_state(db)
    finally:
        await db.drop()
