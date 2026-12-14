"""Migration 0015 tests: ``label_pools.auto_label`` plus the seeded manual pool "My labels".

Runs alembic in subprocesses against throwaway databases it creates and drops itself (same
pattern as ``test_migration_0012_labels_reviews.py``). Covered:

- upgrade 0015 adds the column (``NOT NULL DEFAULT true`` — existing pools keep auto-labelling)
  and seeds exactly one manual pool "My labels" (description, ``auto_label = false``);
- the seed is idempotent: a pool named "My labels" that already exists at 0014 is neither
  duplicated nor converted (it keeps ``auto_label = true``);
- downgrade deletes the seeded pool only while it is still empty and unedited; a filled or
  renamed pool stays;
- up → down → up works.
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

SEEDED_NAME = "My labels"
SEEDED_DESCRIPTION = "Labels you put on papers yourself; never assigned automatically."


class TempDb:
    """A throwaway database plus alembic/scalar helpers (like
    test_migration_0012_labels_reviews.py's)."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.name = f"paperz_r3_mig_{uuid.uuid4().hex[:12]}"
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


@pytest.mark.db
async def test_migration_0015_adds_column_and_seeds_my_labels_once(settings: Settings) -> None:
    tmp = TempDb(settings)
    await tmp.create()
    try:
        await tmp.alembic("upgrade", "0014")  # 0015 chains from 0014
        # A pool that existed before 0015 keeps auto-labelling (the server default backfills it).
        await tmp.execute(
            "INSERT INTO label_pools (name, description) VALUES ('Topics', 'pre-existing')"
        )

        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools

        # Column added, NOT NULL, default true; the pre-existing pool got auto_label = true.
        assert (
            await tmp.scalar(
                "SELECT is_nullable FROM information_schema.columns "
                "WHERE table_name = 'label_pools' AND column_name = 'auto_label'"
            )
            == "NO"
        )
        assert (
            await tmp.scalar(
                "SELECT column_default FROM information_schema.columns "
                "WHERE table_name = 'label_pools' AND column_name = 'auto_label'"
            )
            == "true"
        )
        assert await tmp.scalar("SELECT auto_label FROM label_pools WHERE name = 'Topics'") is True

        # Exactly one seeded manual pool, with the seeded description.
        seeded = await tmp.rows(
            "SELECT name, description, auto_label FROM label_pools WHERE lower(name) = :name",
            {"name": SEEDED_NAME.lower()},
        )
        assert seeded == [(SEEDED_NAME, SEEDED_DESCRIPTION, False)]

        # Idempotent: down to 0014 and back up does not create a second one (the pool still
        # exists at 0014's schema level after the downgrade deleted it... so re-upgrading seeds
        # it again — exactly one row again).
        await tmp.alembic("downgrade", "0014")
        assert (
            await tmp.rows(
                "SELECT 1 FROM label_pools WHERE lower(name) = :name", {"name": SEEDED_NAME.lower()}
            )
            == []
        )
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        assert (
            len(
                await tmp.rows(
                    "SELECT 1 FROM label_pools WHERE lower(name) = :name",
                    {"name": SEEDED_NAME.lower()},
                )
            )
            == 1
        )
        # The pre-existing pool survived the round trip untouched.
        assert await tmp.scalar("SELECT auto_label FROM label_pools WHERE name = 'Topics'") is True
    finally:
        await tmp.drop()


@pytest.mark.db
async def test_migration_0015_does_not_duplicate_or_convert_an_existing_my_labels(
    settings: Settings,
) -> None:
    """A pool the user already named "My labels" before upgrading is kept as-is (still
    auto-labelled, not duplicated); the migration only seeds when no pool has that name."""
    tmp = TempDb(settings)
    await tmp.create()
    try:
        await tmp.alembic("upgrade", "0014")
        await tmp.execute(
            "INSERT INTO label_pools (name, description) VALUES ('my labels', 'user-made pool')"
        )
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        rows = await tmp.rows(
            "SELECT name, description, auto_label FROM label_pools WHERE lower(name) = :name",
            {"name": SEEDED_NAME.lower()},
        )
        # One row only, the user's own: not converted to manual, description unchanged.
        assert rows == [("my labels", "user-made pool", True)]
        # Downgrade must not delete it (description differs from the seeded one).
        await tmp.alembic("downgrade", "0014")
        assert (
            len(
                await tmp.rows(
                    "SELECT 1 FROM label_pools WHERE lower(name) = :name",
                    {"name": SEEDED_NAME.lower()},
                )
            )
            == 1
        )
    finally:
        await tmp.drop()


@pytest.mark.db
async def test_migration_0015_downgrade_keeps_a_filled_seeded_pool(settings: Settings) -> None:
    """Downgrade deletes the seeded pool only while it is still empty (no labels, no labellings)
    and unedited; a pool the user filled is theirs and stays (without the column)."""
    tmp = TempDb(settings)
    await tmp.create()
    try:
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        seeded_id = await tmp.scalar(
            "SELECT id FROM label_pools WHERE lower(name) = :name", {"name": SEEDED_NAME.lower()}
        )

        # Fill it: one label (and a paper + paper_labels row for good measure).
        await tmp.execute(
            "INSERT INTO papers (title, status, pdf_status) VALUES ('p', 'ready', 'found')"
        )
        paper_id = await tmp.scalar("SELECT id FROM papers WHERE title = 'p'")
        await tmp.execute(
            "INSERT INTO labels (pool_id, name, created_by) VALUES (:pool, 'AI Benchmark', 'user')",
            {"pool": seeded_id},
        )
        label_id = await tmp.scalar("SELECT id FROM labels WHERE name = 'AI Benchmark'")
        await tmp.execute(
            "INSERT INTO paper_labels (paper_id, label_id, source) VALUES (:p, :l, 'human')",
            {"p": paper_id, "l": label_id},
        )

        await tmp.alembic("downgrade", "0014")
        # The column is gone; the filled seeded pool stays.
        assert (
            await tmp.scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'label_pools' AND column_name = 'auto_label'"
            )
            == 0
        )
        assert (
            await tmp.scalar(
                "SELECT count(*) FROM label_pools WHERE lower(name) = :name",
                {"name": SEEDED_NAME.lower()},
            )
            == 1
        )
        # And upgrading again does not duplicate it (name exists → no seed).
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        assert (
            await tmp.scalar(
                "SELECT count(*) FROM label_pools WHERE lower(name) = :name",
                {"name": SEEDED_NAME.lower()},
            )
            == 1
        )
        # The surviving pool got the column back with the default (auto_label = true) — it is
        # the user's pool now, not the seeded manual one.
        assert (
            await tmp.scalar(
                "SELECT auto_label FROM label_pools WHERE lower(name) = :name",
                {"name": SEEDED_NAME.lower()},
            )
            is True
        )
    finally:
        await tmp.drop()


@pytest.mark.db
async def test_migration_0015_up_down_up_on_empty_db(settings: Settings) -> None:
    tmp = TempDb(settings)
    await tmp.create()
    try:
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        assert (
            await tmp.scalar(
                "SELECT count(*) FROM label_pools WHERE lower(name) = :name AND auto_label = false",
                {"name": SEEDED_NAME.lower()},
            )
            == 1
        )
        await tmp.alembic("downgrade", "0014")
        assert await tmp.rows("SELECT 1 FROM label_pools") == []
        await tmp.alembic("upgrade", "0021")  # last revision before 0022 drops label_pools
        assert (
            await tmp.scalar(
                "SELECT count(*) FROM label_pools WHERE lower(name) = :name AND auto_label = false",
                {"name": SEEDED_NAME.lower()},
            )
            == 1
        )
    finally:
        await tmp.drop()
