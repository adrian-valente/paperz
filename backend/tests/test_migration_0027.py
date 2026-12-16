"""Migration 0027 (F1, paper_figures) upgrade/downgrade, tested both ways.

Runs against a throwaway database (created and dropped here, like ``test_migration_0024.py``):
upgrade to 0026, populate a paper, then ``upgrade head`` (0027) and check the ``paper_figures``
table — columns and nullability, the unique ``(paper_id, ordinal)`` index, the ``(paper_id, kind)``
index, the kind check constraint, the FK cascade — and insert a row; ``downgrade 0026`` drops the
table; ``upgrade head`` again re-creates it empty on the populated database (no data step).
All alembic runs are subprocesses against the throwaway database.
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
FIGURE_ID = "d0000000-0000-4000-8000-000000000001"

_SEED_SQL = f"""
INSERT INTO papers (id, title, in_library, status, pdf_status)
VALUES ('{PAPER_LIB}', 'library paper', true, 'ready', 'found');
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

    async def fails(self, sql: str, params: dict[str, object] | None = None) -> bool:
        """Whether ``sql`` raises (e.g. a constraint violation)."""
        engine = create_async_engine(self.url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(sql), params or {})
            return False
        except Exception:
            return True
        finally:
            await engine.dispose()


async def _insert_figure(db: Db) -> None:
    await db.exec(
        "INSERT INTO paper_figures (id, paper_id, ordinal, kind, label, caption, page, bbox) "
        "VALUES (:id, :paper, 0, 'figure', '1', 'A caption.', 3, "
        '\'{"page": 3, "x": 72.0, "y": 260.13, "w": 453.55, "h": 56.46}\'::jsonb)',
        {"id": FIGURE_ID, "paper": PAPER_LIB},
    )


async def _check_upgraded(db: Db) -> None:
    """Every rule of the 0027 upgrade, on the populated fixture."""
    cols = {
        row[0]: (row[1] == "YES", row[2])
        for row in await db.rows(
            "SELECT column_name, is_nullable, udt_name FROM information_schema.columns "
            "WHERE table_name = 'paper_figures'"
        )
    }
    assert set(cols) == {
        "id",
        "paper_id",
        "ordinal",
        "kind",
        "label",
        "caption",
        "page",
        "bbox",
        "created_at",
        "updated_at",
    }
    assert cols["id"] == (False, "uuid")
    assert cols["paper_id"] == (False, "uuid")
    assert cols["ordinal"] == (False, "int4")
    assert cols["kind"] == (False, "text")
    assert cols["label"] == (True, "text")
    assert cols["caption"] == (True, "text")
    assert cols["page"] == (True, "int4")
    assert cols["bbox"] == (True, "jsonb")
    assert cols["created_at"] == (False, "timestamptz")
    assert cols["updated_at"] == (False, "timestamptz")

    # the unique (paper_id, ordinal) index and the (paper_id, kind) index — name, uniqueness and
    # indexed columns exactly (pg_get_indexdef, not a substring of the name)
    index_defs = {
        row[0]: row[1]
        for row in await db.rows(
            "SELECT indexname, pg_get_indexdef(indexname::regclass, 0, false) FROM pg_indexes "
            "WHERE tablename = 'paper_figures' ORDER BY indexname"
        )
    }
    assert index_defs == {
        "ix_paper_figures_paper_kind": (
            "CREATE INDEX ix_paper_figures_paper_kind ON public.paper_figures "
            "USING btree (paper_id, kind)"
        ),
        "pk_paper_figures": (
            "CREATE UNIQUE INDEX pk_paper_figures ON public.paper_figures USING btree (id)"
        ),
        "uq_paper_figures_paper_ordinal": (
            "CREATE UNIQUE INDEX uq_paper_figures_paper_ordinal ON public.paper_figures "
            "USING btree (paper_id, ordinal)"
        ),
    }

    # the kind check constraint, named exactly as the naming convention spells it
    constraints = [
        row[0]
        for row in await db.rows(
            "SELECT conname FROM pg_constraint WHERE conrelid = 'paper_figures'::regclass "
            "AND contype = 'c' ORDER BY conname"
        )
    ]
    assert constraints == ["ck_paper_figures_kind"]
    # the FK to papers cascades (behavioral check below too)
    fk = await db.rows(
        "SELECT conname, confdeltype::text FROM pg_constraint "
        "WHERE conrelid = 'paper_figures'::regclass AND contype = 'f'"
    )
    assert fk == [("fk_paper_figures_paper_id_papers", "c")]

    # the FK cascades on paper delete; the kind check constraint rejects other kinds
    await _insert_figure(db)
    assert (
        await db.scalar("SELECT count(*) FROM paper_figures WHERE id = :id", {"id": FIGURE_ID}) == 1
    )
    row = await db.rows(
        "SELECT ordinal, kind, label, caption, page, bbox FROM paper_figures WHERE id = :id",
        {"id": FIGURE_ID},
    )
    expected_bbox = {"page": 3, "x": 72.0, "y": 260.13, "w": 453.55, "h": 56.46}
    assert row == [(0, "figure", "1", "A caption.", 3, expected_bbox)]
    assert await db.fails(
        "INSERT INTO paper_figures (paper_id, ordinal, kind) VALUES (:paper, 1, 'chart')",
        {"paper": PAPER_LIB},
    ), "kind outside figure/table must be rejected"
    assert await db.fails(
        "INSERT INTO paper_figures (paper_id, ordinal, kind) VALUES "
        "('b0000000-0000-4000-8000-000000000099', 0, 'figure')",
    ), "a figure of a missing paper must be rejected"
    await db.exec("DELETE FROM papers WHERE id = :p", {"p": PAPER_LIB})
    assert (
        await db.scalar("SELECT count(*) FROM paper_figures WHERE id = :id", {"id": FIGURE_ID}) == 0
    ), "deleting the paper cascades its figures"
    # re-seed the paper for the next round
    await db.exec(_SEED_SQL)


async def _check_downgraded(db: Db) -> None:
    """The 0027 downgrade drops the table."""
    assert (
        await db.scalar(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'paper_figures'"
        )
        == 0
    )
    # the pre-existing data survived
    assert (
        await db.scalar("SELECT title FROM papers WHERE id = :p", {"p": PAPER_LIB})
        == "library paper"
    )


@pytest.mark.db
async def test_migration_0027_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_f1_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0026")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0027"
        await _check_upgraded(db)

        # ------------------------------------------------------------- downgrade to 0026
        await _alembic(settings, db_name, "downgrade", "0026")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0026"
        await _check_downgraded(db)

        # ------------------------------------------------------------- upgrade again (populated)
        await _alembic(settings, db_name, "upgrade", "head")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0027"
        # no data step: the table exists again but is empty (the downgrade dropped it)
        assert (
            await db.scalar(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = 'paper_figures'"
            )
            == 1
        )
        assert await db.scalar("SELECT count(*) FROM paper_figures") == 0
        assert (
            await db.scalar("SELECT title FROM papers WHERE id = :p", {"p": PAPER_LIB})
            == "library paper"
        )
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')
