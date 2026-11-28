import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.db
async def test_extensions_installed(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT extname FROM pg_extension"))
    assert {"vector", "pg_trgm"} <= set(result.scalars())


@pytest.mark.db
async def test_trigram_similarity_available(db_session: AsyncSession) -> None:
    result = await db_session.execute(text("SELECT similarity('graph networks', 'graph network')"))
    assert result.scalar_one() > 0.5


@pytest.mark.db
async def test_migration_0006_default_depth_1_only_where_still_seeded(settings: Settings) -> None:
    """C1: migration 0006 moves ``exploration.max_depth`` 2 → 1 **only where it is still the
    seeded 2** (never a user's own value), and its downgrade restores 2 only where it is 1.

    Runs upgrade/downgrade steps against a throwaway database (created and dropped here).
    """
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    db_name = f"paperz_c1_mig_{uuid.uuid4().hex[:12]}"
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

    async def set_depth(value: int) -> None:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:  # commit: read back from another connection
                await conn.execute(
                    text(
                        "UPDATE settings SET value = CAST(:v AS jsonb) "
                        "WHERE key = 'exploration.max_depth'"
                    ),
                    {"v": str(value)},
                )
        finally:
            await engine.dispose()

    async def depth() -> object:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return (
                    await conn.execute(
                        text("SELECT value FROM settings WHERE key = 'exploration.max_depth'")
                    )
                ).scalar_one()
        finally:
            await engine.dispose()

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "0005")  # 0002 seeded the row with 2
        assert await depth() == 2
        # A user's own value (3) survives upgrade and downgrade of 0006 untouched.
        await set_depth(3)
        await alembic("upgrade", "head")
        assert await depth() == 3
        await alembic("downgrade", "0005")
        assert await depth() == 3
        # The seeded 2 becomes 1 on upgrade, and 1 goes back to 2 on downgrade.
        await set_depth(2)
        await alembic("upgrade", "head")
        assert await depth() == 1
        await alembic("downgrade", "0005")
        assert await depth() == 2
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
