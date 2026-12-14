"""Migration 0023 (R1, reference search status) upgrade/downgrade data rules, tested both ways.

Runs against a throwaway database (created and dropped here, like
``test_migration_0022_label_vocabulary.py``): upgrade to 0022, populate every affected state
with raw SQL, then ``upgrade head`` (0023) and check every rule; ``downgrade 0022`` and check the
structure is back; ``upgrade head`` again and re-check on the populated database. All alembic
runs are subprocesses against the throwaway database.

The populated state at 0022 includes:

- a library paper with a **raw** edge (``cited_id IS NULL``) — must become ``pending``;
- a library paper with a **linked** edge — must stay NULL;
- a non-library (reference) paper with a raw edge — must stay NULL (only library raw edges are
  marked);
- the partial index and the three columns exist, the enum type has the four values.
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

PAPER_LIB_A = "b0000000-0000-4000-8000-000000000001"  # library paper with a raw edge
PAPER_LIB_B = "b0000000-0000-4000-8000-000000000002"  # library paper with a linked edge
PAPER_REF = "b0000000-0000-4000-8000-000000000003"  # reference (in_library = false), raw edge
PAPER_CITED = "b0000000-0000-4000-8000-000000000004"  # cited paper of the linked edge

EDGE_RAW_LIB = "c0000000-0000-4000-8000-000000000001"
EDGE_LINKED_LIB = "c0000000-0000-4000-8000-000000000002"
EDGE_RAW_REF = "c0000000-0000-4000-8000-000000000003"

_SEED_SQL = f"""
INSERT INTO papers (id, title, in_library, status, pdf_status)
VALUES
  ('{PAPER_LIB_A}', 'library paper A', true, 'ready', 'found'),
  ('{PAPER_LIB_B}', 'library paper B', true, 'ready', 'found'),
  ('{PAPER_REF}', 'reference paper', false, 'unprocessed', 'unknown'),
  ('{PAPER_CITED}', 'cited paper', false, 'unprocessed', 'unknown');

INSERT INTO citations (id, citing_id, cited_id, raw_reference, sources, contexts)
VALUES
  ('{EDGE_RAW_LIB}', '{PAPER_LIB_A}', NULL, 'A raw ref of a library paper.', '{{s2}}', '{{}}'),
  ('{EDGE_LINKED_LIB}', '{PAPER_LIB_B}', '{PAPER_CITED}', NULL, '{{s2}}', '{{}}'),
  ('{EDGE_RAW_REF}', '{PAPER_REF}', NULL, 'A raw ref of a reference. (2020).', '{{s2}}', '{{}}');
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
    """Every rule of the 0023 upgrade, on the populated fixture."""
    # the enum type and its values
    labels = await db.rows(
        "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE t.typname = 'reference_search_status' ORDER BY 1"
    )
    assert [row[0] for row in labels] == ["no_match", "not_searchable", "pending", "web"]
    # the columns
    cols = {
        row[0]: (row[1] == "YES", row[2])
        for row in await db.rows(
            "SELECT column_name, is_nullable, udt_name FROM information_schema.columns "
            "WHERE table_name = 'citations' AND column_name IN "
            "('search_status', 'search_attempts', 'searched_at')"
        )
    }
    assert set(cols) == {"search_status", "search_attempts", "searched_at"}
    assert cols["search_status"] == (True, "reference_search_status")
    assert cols["search_attempts"] == (False, "int4")
    assert cols["searched_at"] == (True, "timestamptz")
    default = await db.scalar(
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'citations' AND column_name = 'search_attempts'"
    )
    assert default == "0"
    # the partial index
    indexes = {
        row[0]: (bool(row[1]), row[2])
        for row in await db.rows(
            "SELECT i.relname, ix.indisunique, pg_get_indexdef(ix.indexrelid) "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname = 'citations' "
            "AND i.relname = 'ix_citations_search_pending'"
        )
    }
    _unique, indexdef = indexes["ix_citations_search_pending"]
    assert _unique is False
    assert "search_status = 'pending'::reference_search_status" in indexdef
    # the data rule: raw edge of a library paper -> pending; linked edge and non-library raw
    # edge -> NULL; attempts default 0
    statuses = dict(
        (str(row[0]), row[1]) for row in await db.rows("SELECT id, search_status FROM citations")
    )
    assert statuses == {
        EDGE_RAW_LIB: "pending",
        EDGE_LINKED_LIB: None,
        EDGE_RAW_REF: None,
    }
    assert (
        await db.scalar("SELECT search_attempts FROM citations WHERE id = :e", {"e": EDGE_RAW_LIB})
        == 0
    )
    assert (
        await db.scalar("SELECT searched_at FROM citations WHERE id = :e", {"e": EDGE_RAW_LIB})
        is None
    )


async def _check_downgraded(db: Db) -> None:
    """The 0023 downgrade: the index, the columns and the type are gone."""
    cols = {
        row[0]
        for row in await db.rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'citations'"
        )
    }
    assert "search_status" not in cols
    assert "search_attempts" not in cols
    assert "searched_at" not in cols
    indexes = {
        row[0]
        for row in await db.rows(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename = 'citations'"
        )
    }
    assert "ix_citations_search_pending" not in indexes
    assert (
        await db.scalar(
            "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typname = 'reference_search_status'"
        )
        == 0
    )
    # the data survived the round trip
    assert await db.scalar("SELECT count(*) FROM citations") == 3


@pytest.mark.db
async def test_migration_0023_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_r1_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0022")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)

        # ------------------------------------------------------------- downgrade to 0022
        await _alembic(settings, db_name, "downgrade", "0022")
        await _check_downgraded(db)

        # ------------------------------------------------------------- upgrade again (populated)
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')
