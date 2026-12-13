"""Migration 0021 (D1): the ``source_name`` enum gains ``datacite`` and ``landing_page``,
tested both ways.

Runs against a throwaway database (created and dropped here, like ``test_migrations.py``):
upgrade to 0020, rename the two values away (the state of a database migrated before this
round — on a fresh database 0002 already created them from the live contracts, so 0021's
``ADD VALUE IF NOT EXISTS`` is a guarded no-op there), then ``upgrade head`` (0021) and check
both values exist **and are usable** (an INSERT of an ``artifacts`` row carrying each new
value); ``downgrade 0020`` and check the values stay (PostgreSQL cannot drop enum values —
the downgrade leaves them in place, as documented on the revision); ``upgrade head`` again
and re-check. All alembic runs are subprocesses against the throwaway database.
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.db

NEW_VALUES = ("datacite", "landing_page")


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

    async def exec(self, sql: str, params: dict[str, object] | None = None) -> None:
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(sql), params or {})
        finally:
            await engine.dispose()


async def _enum_values(db: Db) -> set[str]:
    engine = create_async_engine(db.url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            return set(
                (
                    await conn.execute(
                        text(
                            "SELECT e.enumlabel FROM pg_enum e "
                            "JOIN pg_type t ON t.oid = e.enumtypid "
                            "WHERE t.typname = 'source_name'"
                        )
                    )
                )
                .scalars()
                .all()
            )
    finally:
        await engine.dispose()


@pytest.mark.db
async def test_migration_0021_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_d1_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0020")
        # On a fresh database 0002 already created the enum from the live contracts, so the two
        # values exist at 0020 already (0021's ADD VALUE IF NOT EXISTS is a no-op there). To also
        # exercise the add path of an *old* database, rename them away first — the state a
        # database migrated before this round is in.
        for value in NEW_VALUES:
            if value in await _enum_values(db):
                await db.exec(f"ALTER TYPE source_name RENAME VALUE '{value}' TO '{value}_pre_d1'")
        assert not (set(NEW_VALUES) & await _enum_values(db))

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        values_at_head = await _enum_values(db)
        assert set(NEW_VALUES) <= values_at_head

        # The new values are usable: an artifacts row can carry either of them.
        paper_id = "11111111-1111-4111-8111-111111111111"
        await db.exec(
            "INSERT INTO papers (id, title, status, pdf_status) "
            "VALUES (:id, 'datacite source paper', 'unprocessed', 'unknown')",
            {"id": paper_id},
        )
        for value in NEW_VALUES:
            await db.exec(
                "INSERT INTO artifacts (paper_id, kind, url, source) "
                "VALUES (:pid, 'landing_url', :url, :source)",
                {"pid": paper_id, "url": f"https://example.org/{value}", "source": value},
            )
        assert (
            await db.scalar(
                "SELECT count(*) FROM artifacts WHERE source::text = ANY(:values)",
                {"values": list(NEW_VALUES)},
            )
            == 2
        )

        # ------------------------------------------------------------- downgrade to 0020
        await _alembic(settings, db_name, "downgrade", "0020")
        # PostgreSQL cannot drop enum values: the downgrade leaves them in place (inert).
        assert set(NEW_VALUES) <= await _enum_values(db)

        # ------------------------------------------------------------- upgrade again
        await _alembic(settings, db_name, "upgrade", "head")
        assert set(NEW_VALUES) <= await _enum_values(db)
    finally:
        await _admin(settings, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
