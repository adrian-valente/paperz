"""Migration 0024 (R3, citation details) upgrade/downgrade, tested both ways.

Runs against a throwaway database (created and dropped here, like
``test_migration_0023.py``): upgrade to 0023, populate a citations row with raw fields, then
``upgrade head`` (0024) and check the three new columns exist and are NULL-able text with no
data step; ``downgrade 0023`` and check the columns are gone; ``upgrade head`` again and
re-check on the populated database. All alembic runs are subprocesses against the throwaway
database.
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

PAPER_LIB = "b0000000-0000-4000-8000-000000000001"
EDGE_RAW = "c0000000-0000-4000-8000-000000000001"

_SEED_SQL = f"""
INSERT INTO papers (id, title, in_library, status, pdf_status)
VALUES ('{PAPER_LIB}', 'library paper', true, 'ready', 'found');

INSERT INTO citations
  (id, citing_id, cited_id, raw_reference, raw_title, raw_year, raw_venue, sources, contexts)
VALUES
  ('{EDGE_RAW}', '{PAPER_LIB}', NULL, 'Hubel, Wiesel (1962). J. Physiol.',
   NULL, 1962, 'J. Physiol.', '{{grobid}}', '{{}}');
"""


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


async def _check_upgraded(db: Db) -> None:
    """Every rule of the 0024 upgrade, on the populated fixture: three nullable text columns,
    no data step (the seeded row keeps NULLs)."""
    cols = {
        row[0]: (row[1] == "YES", row[2])
        for row in await db.rows(
            "SELECT column_name, is_nullable, udt_name FROM information_schema.columns "
            "WHERE table_name = 'citations' AND column_name IN "
            "('raw_volume', 'raw_first_page', 'raw_last_page')"
        )
    }
    assert set(cols) == {"raw_volume", "raw_first_page", "raw_last_page"}
    assert cols["raw_volume"] == (True, "text")
    assert cols["raw_first_page"] == (True, "text")
    assert cols["raw_last_page"] == (True, "text")
    # no data step: the pre-existing raw edge keeps NULL in all three columns
    row = await db.rows(
        "SELECT raw_volume, raw_first_page, raw_last_page FROM citations WHERE id = :e",
        {"e": EDGE_RAW},
    )
    assert row == [(None, None, None)]
    # the 0023 columns are still there
    assert (
        await db.scalar(
            "SELECT count(*) FROM information_schema.columns WHERE table_name = 'citations' "
            "AND column_name = 'search_status'"
        )
        == 1
    )


async def _check_downgraded(db: Db) -> None:
    """The 0024 downgrade drops the three columns; the data survived the round trip."""
    cols = {
        row[0]
        for row in await db.rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'citations'"
        )
    }
    assert "raw_volume" not in cols
    assert "raw_first_page" not in cols
    assert "raw_last_page" not in cols
    assert "search_status" in cols
    assert await db.scalar("SELECT count(*) FROM citations") == 1


@pytest.mark.db
async def test_migration_0024_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_r3_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0023")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)

        # ------------------------------------------------------------- downgrade to 0023
        await _alembic(settings, db_name, "downgrade", "0023")
        await _check_downgraded(db)

        # ------------------------------------------------------------- upgrade again (populated)
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')
