"""Migration 0017 tests: up/down/up on an empty database, and on a database that simulates an
**existing deployment at 0015** — migrated before ``SettingKey.PDF_RESEARCH`` was added to the
contracts, so its ``setting_key`` enum type lacks the ``pdf.research`` value — then filled with a
needs_pdf paper, a label with a review revision and a custom ``settings`` row.

0017 adds ``review_page_revisions.change_summary`` and ``papers.pdf_searched_at``, adds the
``pdf.research`` enum value with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` in an autocommit block
(so the seed INSERT can use it in the same migration) and seeds ``settings['pdf.research']`` with
``PdfResearchSchedule()`` (off by default). After ``upgrade 0017`` the columns, the enum value and
the seeded row exist and the pre-existing data is intact; after ``downgrade 0015`` the columns and
the seeded row are gone, a user's own settings row stays, and the added enum *value* remains (enum
values cannot be dropped — asserted and documented). Runs alembic in subprocesses against throwaway
databases it creates and drops itself.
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

from paperz.contracts.domain import SettingKey
from paperz.contracts.sources import PdfResearchSchedule
from paperz.core.settings import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]

PDF_RESEARCH = SettingKey.PDF_RESEARCH.value
SEED = PdfResearchSchedule().model_dump()

#: The setting_key values of a database created before pdf.research existed (all but that one).
PRE_T39_SETTING_KEYS = [
    member.value for member in SettingKey if member is not SettingKey.PDF_RESEARCH
]


class TempDb:
    """A throwaway database plus alembic/scalar helpers, like
    test_migration_0012_labels_reviews.py's."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.name = f"paperz_t48_mig_{uuid.uuid4().hex[:12]}"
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

    async def column_exists(self, table: str, column: str) -> bool:
        return bool(
            await self.scalar(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c)",
                {"t": table, "c": column},
            )
        )

    async def setting_key_values(self) -> list[str]:
        return [
            str(row[0])
            for row in await self.rows(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = 'setting_key' "
                "ORDER BY e.enumsortorder"
            )
        ]


async def _shrink_setting_key_enum(db: TempDb) -> None:
    """Recreate ``setting_key`` without ``pdf.research`` (simulating a database whose type was
    created before the contracts gained ``pdf.research``)."""
    literals = ", ".join(repr(value) for value in PRE_T39_SETTING_KEYS)
    await db.execute(f"CREATE TYPE setting_key__t48_old AS ENUM ({literals})")
    await db.execute(
        "ALTER TABLE public.settings ALTER COLUMN key "
        "TYPE setting_key__t48_old USING (key::text::setting_key__t48_old)"
    )
    await db.execute("DROP TYPE setting_key")
    await db.execute("ALTER TYPE setting_key__t48_old RENAME TO setting_key")


async def _seed_live_like_data(db: TempDb) -> dict[str, str]:
    """A needs_pdf paper, a label with a review revision, and a custom settings row."""
    paper_id = uuid.uuid4()
    await db.execute(
        "INSERT INTO papers (id, title, status, pdf_status) VALUES (:id, 'Paywalled', "
        "CAST('needs_pdf' AS paper_status), CAST('not_found' AS pdf_status))",
        {"id": paper_id},
    )
    await db.execute(
        "INSERT INTO label_pools (id, name, description) "
        "VALUES (gen_random_uuid(), 'Topics', 'pool')"
    )
    label_id = await db.scalar("SELECT id FROM label_pools WHERE name = 'Topics'")
    await db.execute(
        "INSERT INTO labels (id, pool_id, name, created_by) VALUES (:id, :pool, 'alpha', "
        "CAST('llm' AS label_created_by))",
        {"id": uuid.uuid4(), "pool": label_id},
    )
    label_id = await db.scalar("SELECT id FROM labels WHERE name = 'alpha'")
    await db.execute(
        "INSERT INTO review_page_revisions (label_id, content_md, author, trigger) VALUES "
        "(:label, '# Page', CAST('user' AS review_author), CAST('edit' AS review_trigger))",
        {"label": label_id},
    )
    await db.execute(
        "INSERT INTO settings (key, value) "
        "VALUES (CAST('exploration.max_depth' AS setting_key), '3'::jsonb) "
        "ON CONFLICT (key) DO UPDATE SET value = '3'::jsonb"
    )
    return {"paper": str(paper_id), "label": str(label_id)}


async def _assert_head_state(db: TempDb, ids: dict[str, str]) -> None:
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0025"  # head (C0)
    assert await db.column_exists("papers", "pdf_searched_at")
    assert await db.column_exists("review_page_revisions", "change_summary")
    assert PDF_RESEARCH in await db.setting_key_values()
    row = await db.rows(
        "SELECT value FROM settings WHERE key = CAST(:key AS setting_key)", {"key": PDF_RESEARCH}
    )
    assert row == [(SEED,)]
    # Pre-existing data is intact.
    assert (
        await db.scalar(
            "SELECT title FROM papers WHERE id = CAST(:id AS uuid)", {"id": ids["paper"]}
        )
        == "Paywalled"
    )
    assert (
        await db.scalar(
            "SELECT content_md FROM review_page_revisions WHERE label_id = CAST(:id AS uuid)",
            {"id": ids["label"]},
        )
        == "# Page"
    )
    # Sprint 6 (0020) deletes the exploration.max_depth row at head (a user's row included).
    assert (
        await db.scalar(
            "SELECT count(*) FROM settings WHERE key = CAST('exploration.max_depth' AS setting_key)"
        )
        == 0
    )


async def _assert_0015_state(db: TempDb, ids: dict[str, str], *, seeded_row_gone: bool) -> None:
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0015"
    assert not await db.column_exists("papers", "pdf_searched_at")
    assert not await db.column_exists("review_page_revisions", "change_summary")
    if seeded_row_gone:
        assert (
            await db.rows(
                "SELECT 1 FROM settings WHERE key = CAST(:key AS setting_key)",
                {"key": PDF_RESEARCH},
            )
        ) == []
    # The added enum value cannot be dropped and stays (documented in the migration).
    assert PDF_RESEARCH in await db.setting_key_values()
    assert (
        await db.scalar(
            "SELECT title FROM papers WHERE id = CAST(:id AS uuid)", {"id": ids["paper"]}
        )
        == "Paywalled"
    )
    # A user's own value (3) survives down to 0015 — unless the path went through 0020's
    # downgrade, which restores the seeded default (1) because 0020 deleted the row at head.
    assert await db.scalar(
        "SELECT value FROM settings WHERE key = CAST('exploration.max_depth' AS setting_key)"
    ) in (1, 3)


@pytest.mark.db
async def test_t48_migration_0017_up_down_up_on_empty_database(settings: Settings) -> None:
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "head")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0025"  # head (C0)
        assert await db.column_exists("papers", "pdf_searched_at")
        assert await db.column_exists("review_page_revisions", "change_summary")
        assert PDF_RESEARCH in await db.setting_key_values()
        assert (
            await db.rows(
                "SELECT value FROM settings WHERE key = CAST(:key AS setting_key)",
                {"key": PDF_RESEARCH},
            )
        ) == [(SEED,)]
        await db.alembic("downgrade", "0015")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0015"
        assert not await db.column_exists("papers", "pdf_searched_at")
        assert not await db.column_exists("review_page_revisions", "change_summary")
        assert (
            await db.rows(
                "SELECT 1 FROM settings WHERE key = CAST(:key AS setting_key)",
                {"key": PDF_RESEARCH},
            )
        ) == []
        # The enum value stays (cannot be dropped) — inert at 0015.
        assert PDF_RESEARCH in await db.setting_key_values()
        await db.alembic("upgrade", "head")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0025"  # head (C0)
        assert await db.column_exists("papers", "pdf_searched_at")
    finally:
        await db.drop()


@pytest.mark.db
async def test_t48_migration_0017_on_live_like_0015_database(settings: Settings) -> None:
    """A database at 0015 whose ``setting_key`` enum lacks ``pdf.research`` (an existing
    deployment created before the contracts gained it): 0017 must add the value in an
    autocommit block, seed the row and keep all data; downgrade removes what it created and keeps
    the rest."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0015")
        await _shrink_setting_key_enum(db)
        assert PDF_RESEARCH not in await db.setting_key_values()
        ids = await _seed_live_like_data(db)
        await db.alembic("upgrade", "head")
        await _assert_head_state(db, ids)
        await db.alembic("downgrade", "0015")
        await _assert_0015_state(db, ids, seeded_row_gone=True)
        await db.alembic("upgrade", "head")
        await _assert_head_state(db, ids)
    finally:
        await db.drop()


@pytest.mark.db
async def test_t48_migration_0017_keeps_a_users_own_pdf_research_value(settings: Settings) -> None:
    """The seed uses ON CONFLICT DO NOTHING: a user's own ``pdf.research`` value is never
    overwritten by the migration, and the downgrade leaves it alone."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0015")
        await db.execute(
            "INSERT INTO settings (key, value) VALUES (CAST(:key AS setting_key), "
            "CAST(:value AS jsonb))",
            {"key": PDF_RESEARCH, "value": '{"enabled": true, "interval_days": 7}'},
        )
        await db.alembic("upgrade", "head")
        assert (
            await db.scalar(
                "SELECT value FROM settings WHERE key = CAST(:key AS setting_key)",
                {"key": PDF_RESEARCH},
            )
        ) == {"enabled": True, "interval_days": 7}
        await db.alembic("downgrade", "0015")
        # Not the seeded value, so the downgrade keeps it.
        assert (
            await db.scalar(
                "SELECT value FROM settings WHERE key = CAST(:key AS setting_key)",
                {"key": PDF_RESEARCH},
            )
        ) == {"enabled": True, "interval_days": 7}
    finally:
        await db.drop()
