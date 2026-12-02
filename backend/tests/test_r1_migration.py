"""R1 tests: migration 0014 (``citations.raw_*`` columns + backfill of existing raw rows).

Runs upgrade/downgrade steps against a throwaway database (created and dropped here), like
``test_migrations.py``: the database is brought to 0013, raw citation rows are inserted with
their ``raw_reference`` strings, then 0014 runs and the backfill is checked (plausible titles
get title/year/authors, URLs in the raw string land in ``raw_url``, junk fragments and resolved
rows stay NULL); downgrade drops the columns; upgrade again re-backfills.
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

CITING_ID = "11111111-1111-4111-8111-111111111111"
CITED_ID = "22222222-2222-4111-8111-222222222222"
RAW_WITH_TITLE = (
    "Alec Radford, Jong Wook Kim, Ilya Sutskever. "
    "Learning transferable visual models from natural language supervision. (2021). "
    "International Conference on Machine Learning (ICML)"
)
RAW_WITH_URL = "Jane Doe. A Study of Things. 2020. https://example.org/paper"
RAW_JUNK = "We provide examples of the pre-training tasks in the following"
RAW_RESOLVED = "Some Resolved Reference. 2019. https://example.org/resolved"


async def test_migration_0014_raw_reference_fields_backfill(settings: Settings) -> None:
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    db_name = f"paperz_r1_mig_{uuid.uuid4().hex[:12]}"
    tmp_url = url.set(database=db_name).render_as_string(hide_password=False)
    env = {**os.environ, "PAPERZ_DATABASE_URL": tmp_url}

    async def admin(sql: str) -> None:
        engine = create_async_engine(admin_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(text(sql))
        finally:
            await engine.dispose()

    async def alembic(*args: str) -> None:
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

    async def run(sql: str, params: dict[str, object] | None = None) -> list[tuple[Any, ...]]:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                result = await conn.execute(text(sql), params or {})
                if not result.returns_rows:
                    await conn.commit()  # writes must persist across connections
                    return []
                return list(result)
        finally:
            await engine.dispose()

    async def raw_rows() -> dict[str, tuple[Any, ...]]:
        rows = await run(
            "SELECT raw_reference, raw_title, raw_year, raw_authors, raw_venue, raw_url "
            "FROM citations ORDER BY created_at, id"
        )
        return {row[0]: tuple(row[1:]) for row in rows}

    async def column_count() -> int:
        rows = await run(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'citations' AND column_name IN "
            "('raw_title','raw_year','raw_authors','raw_venue','raw_url')"
        )
        return int(rows[0][0])

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "0013")
        assert await column_count() == 0
        await run(
            "INSERT INTO papers (id, title, status, pdf_status) VALUES "
            f"('{CITING_ID}', 'Citing paper', 'ready', 'found'), "
            f"('{CITED_ID}', 'Cited paper', 'ready', 'found')"
        )
        await run(
            "INSERT INTO citations (citing_id, cited_id, raw_reference) VALUES "
            f"('{CITING_ID}', NULL, :r1), "
            f"('{CITING_ID}', NULL, :r2), "
            f"('{CITING_ID}', NULL, :r3), "
            f"('{CITING_ID}', '{CITED_ID}', :r4)",
            {"r1": RAW_WITH_TITLE, "r2": RAW_WITH_URL, "r3": RAW_JUNK, "r4": RAW_RESOLVED},
        )

        # --- upgrade to head (0014): columns added and raw rows backfilled ----------------
        await alembic("upgrade", "head")
        assert await column_count() == 5
        rows = await raw_rows()
        title, year, authors, venue, url = rows[RAW_WITH_TITLE]
        assert title == "Learning transferable visual models from natural language supervision"
        assert year == 2021
        assert authors == "A. Radford"
        assert venue is None
        assert url is None
        title, year, authors, venue, url = rows[RAW_WITH_URL]
        assert title == "A Study of Things"
        assert year == 2020
        assert authors == "J. Doe"
        assert url == "https://example.org/paper"
        # junk fragment: no plausible title -> no title/year/authors (and no URL here)
        assert rows[RAW_JUNK] == (None, None, None, None, None)
        # resolved row (cited_id set): not backfilled
        assert rows[RAW_RESOLVED] == (None, None, None, None, None)

        # --- downgrade to 0013: the five columns are gone --------------------------------
        await alembic("downgrade", "0013")
        assert await column_count() == 0

        # --- upgrade again: columns return and the raw rows are backfilled again ---------
        await alembic("upgrade", "head")
        assert await column_count() == 5
        rows = await raw_rows()
        assert rows[RAW_WITH_TITLE][0] == (
            "Learning transferable visual models from natural language supervision"
        )
        assert rows[RAW_WITH_URL][4] == "https://example.org/paper"
        assert rows[RAW_JUNK] == (None, None, None, None, None)
        assert rows[RAW_RESOLVED] == (None, None, None, None, None)
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
