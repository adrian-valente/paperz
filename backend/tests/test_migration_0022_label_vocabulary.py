"""Migration 0022 (P1, one label vocabulary) upgrade/downgrade data rules, tested both ways.

Runs against a throwaway database (created and dropped here, like
``test_migration_0020_library_model.py``): upgrade to 0021, populate every affected state with
raw SQL, then ``upgrade head`` (0022) and check every rule; ``downgrade 0021`` and check the
structure is back; ``upgrade head`` again and re-check. All alembic runs are subprocesses
against the throwaway database.

The populated state at 0021 includes:

- same-name labels in two pools ("Diffusion Models" in Topics and "diffusion models" in
  Methods), one carrying a human row and one only LLM rows on the same library paper;
- another same-name group ("Graph Neural Networks" / "GRAPH NEURAL NETWORKS") whose survivor
  has no review page while the loser has one (the page moves);
- conflicting aliases (a duplicate of the survivor's alias, an alias equal to a live label's
  name, and a movable one);
- a review page on each side of the first group (the loser's page stays: the survivor has one);
- a manual-pool label ("AI Benchmark" in "My labels");
- a label merged before 0022 (plus one chained into it).
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings

BACKEND_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.db

POOL_TOPICS = "a0000000-0000-4000-8000-000000000001"
POOL_METHODS = "a0000000-0000-4000-8000-000000000002"

PAPER_A = "b0000000-0000-4000-8000-000000000001"  # library paper carrying rows on both sides
PAPER_B = "b0000000-0000-4000-8000-000000000002"  # library paper, usage counts
PAPER_REF = "b0000000-0000-4000-8000-000000000003"  # reference (in_library = false)

L_A = "c0000000-0000-4000-8000-000000000001"  # Topics "Diffusion Models" (human row -> survivor)
L_B = "c0000000-0000-4000-8000-000000000002"  # Methods "diffusion models" (LLM rows only)
L_D = "c0000000-0000-4000-8000-000000000004"  # Topics "Graph Neural Networks" (survivor, no page)
L_E = "c0000000-0000-4000-8000-000000000005"  # Methods "graph  neural networks" (page moves)
L_C = "c0000000-0000-4000-8000-000000000003"  # Methods "Graph Nets" (alias == live name)
L_M = "c0000000-0000-4000-8000-000000000006"  # manual pool "AI Benchmark"
L_Y = "c0000000-0000-4000-8000-000000000007"  # Topics "Survivor Old" (merge target)
L_X = "c0000000-0000-4000-8000-000000000008"  # Methods "Merged Old" (merged into L_Y pre-0022)
L_Z = "c0000000-0000-4000-8000-000000000009"  # Methods "Chained" (merged into L_X pre-0022)

_SEED_SQL = f"""
INSERT INTO papers (id, title, in_library, status, pdf_status)
VALUES
  ('{PAPER_A}', 'library paper A', true, 'ready', 'found'),
  ('{PAPER_B}', 'library paper B', true, 'ready', 'found'),
  ('{PAPER_REF}', 'reference paper', false, 'unprocessed', 'unknown');

-- migration 0015 already seeded the manual pool "My labels" (reused for L_M)
INSERT INTO label_pools (id, name, description, auto_label)
VALUES
  ('{POOL_TOPICS}', 'Topics', 'topics pool', true),
  ('{POOL_METHODS}', 'Methods', 'methods pool', true);

INSERT INTO labels (id, pool_id, name, description, created_by)
VALUES
  ('{L_A}', '{POOL_TOPICS}', 'Diffusion Models', 'd', 'llm'),
  ('{L_B}', '{POOL_METHODS}', 'diffusion models', 'd', 'llm'),
  ('{L_C}', '{POOL_METHODS}', 'Graph Nets', 'd', 'llm'),
  ('{L_D}', '{POOL_TOPICS}', 'Graph Neural Networks', 'd', 'llm'),
  ('{L_E}', '{POOL_METHODS}', 'GRAPH NEURAL NETWORKS', 'd', 'llm'),
  ('{L_M}', (SELECT id FROM label_pools WHERE lower(name) = 'my labels'),
   'AI Benchmark', 'd', 'user'),
  ('{L_Y}', '{POOL_TOPICS}', 'Survivor Old', 'd', 'llm'),
  ('{L_X}', '{POOL_METHODS}', 'Merged Old', 'd', 'llm'),
  ('{L_Z}', '{POOL_METHODS}', 'Chained', 'd', 'llm');

UPDATE labels SET merged_into = '{L_Y}' WHERE id = '{L_X}';
UPDATE labels SET merged_into = '{L_X}' WHERE id = '{L_Z}';

-- paper_labels: L_A carries a human row and an LLM row (conf 0.5) on PAPER_A.
-- L_B carries only LLM rows: conf 0.9 on PAPER_A (conflict, higher confidence wins) and one on
-- the reference (rows move too). L_D is the most used on library papers (survivor of group 2).
INSERT INTO paper_labels (paper_id, label_id, source, rejected, confidence, rationale)
VALUES
  ('{PAPER_A}', '{L_A}', 'human', false, NULL, NULL),
  ('{PAPER_A}', '{L_A}', 'llm', false, 0.5, 'from A'),
  ('{PAPER_A}', '{L_B}', 'llm', false, 0.9, 'from B'),
  ('{PAPER_REF}', '{L_B}', 'llm', false, 0.7, 'reference row'),
  ('{PAPER_A}', '{L_D}', 'llm', false, 0.8, 'usage d2'),
  ('{PAPER_B}', '{L_D}', 'llm', false, 0.8, 'usage d'),
  ('{PAPER_B}', '{L_D}', 'human', false, NULL, NULL),
  ('{PAPER_B}', '{L_E}', 'llm', false, 0.8, 'usage e'),
  ('{PAPER_B}', '{L_Y}', 'llm', false, 0.8, 'usage y');

-- aliases: L_A has 'diffusion', L_B has 'DIFFUSION' (a duplicate, dropped) and 'gen models'
-- (movable), L_C has an alias equal to the live label L_A's name (dropped).
INSERT INTO label_aliases (label_id, pool_id, alias)
VALUES
  ('{L_A}', '{POOL_TOPICS}', 'diffusion'),
  ('{L_B}', '{POOL_METHODS}', 'DIFFUSION'),
  ('{L_B}', '{POOL_METHODS}', 'gen models'),
  ('{L_C}', '{POOL_METHODS}', 'Diffusion Models');

-- review pages on each side of both groups
INSERT INTO review_pages (label_id, content_md, updated_by_llm)
VALUES
  ('{L_A}', '# A page', true),
  ('{L_B}', '# B page', true),
  ('{L_E}', '# E page', true);

-- a pool labelling row (dropped by 0022)
INSERT INTO paper_pool_labelings (paper_id, pool_id, model, prompt_version, pool_version, stale)
VALUES ('{PAPER_A}', '{POOL_TOPICS}', 'mistral/mistral-large-4', 'label_paper@v1', 1, false);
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
    """Every rule of the 0022 upgrade, on the populated fixture."""
    # 1: the pool tables/columns are gone; paper_labelings exists and is empty
    tables = {
        row[0]
        for row in await db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    assert "label_pools" not in tables
    assert "paper_pool_labelings" not in tables
    assert "paper_labelings" in tables
    cols = {
        row[0]
        for row in await db.rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'labels'"
        )
    }
    assert "pool_id" not in cols
    alias_cols = {
        row[0]
        for row in await db.rows(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'label_aliases'"
        )
    }
    assert "pool_id" not in alias_cols
    assert await db.scalar("SELECT count(*) FROM paper_labelings") == 0

    # 2: unique indexes
    indexes = {
        row[0]: (row[1], row[2])
        for row in await db.rows(
            "SELECT i.relname, ix.indisunique, ix.indpred IS NOT NULL "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname IN ('labels', 'label_aliases')"
        )
    }
    assert indexes["uq_labels_name"] == (True, True)
    assert indexes["uq_label_aliases_alias"] == (True, False)
    # names unique among live labels
    assert (
        await db.scalar(
            "SELECT count(*) FROM (SELECT lower(name) FROM labels WHERE merged_into IS NULL "
            "GROUP BY lower(name) HAVING count(*) > 1) dup"
        )
        == 0
    )

    # 3: same-name merge — L_A (human row) is the survivor of L_B
    assert await db.scalar(f"SELECT merged_into FROM labels WHERE id = '{L_B}'") == uuid.UUID(L_A)
    # L_B's LLM row on PAPER_A conflicted with L_A's (0.5): the higher confidence (0.9) won and
    # the loser row is gone; the human row is untouched; the reference row moved too.
    rows = await db.rows(
        f"SELECT paper_id, source, rejected, confidence, rationale FROM paper_labels "
        f"WHERE label_id = '{L_A}' ORDER BY paper_id, source"
    )
    # (enum source order: llm before human)
    assert [
        (str(r[0]), str(r[1]), bool(r[2]), float(r[3]) if r[3] is not None else None, str(r[4]))
        for r in rows
    ] == [
        (PAPER_A, "llm", False, 0.9, "from B"),
        (PAPER_A, "human", False, None, "None"),
        (PAPER_REF, "llm", False, 0.7, "reference row"),
    ]
    assert await db.scalar(f"SELECT count(*) FROM paper_labels WHERE label_id = '{L_B}'") == 0

    # 4: aliases — the duplicate and the live-name alias are gone, 'gen models' moved to L_A
    aliases = {
        (str(r[0]), str(r[1]))
        for r in await db.rows("SELECT label_id, alias FROM label_aliases ORDER BY alias")
    }
    assert aliases == {(L_A, "diffusion"), (L_A, "gen models")}

    # 5: review pages — group 2: the survivor L_D had none, so L_E's page moved to it;
    # group 1: L_A had a page, so L_B's page stays on L_B (the merged label).
    pages = {
        str(r[0]): str(r[1]) for r in await db.rows("SELECT label_id, content_md FROM review_pages")
    }
    assert pages == {L_A: "# A page", L_B: "# B page", L_D: "# E page"}

    # 6: the manual-pool label and the pre-0022 merges survive
    assert await db.scalar(f"SELECT name FROM labels WHERE id = '{L_M}'") == "AI Benchmark"
    assert await db.scalar(f"SELECT merged_into FROM labels WHERE id = '{L_X}'") == uuid.UUID(L_Y)
    assert await db.scalar(f"SELECT merged_into FROM labels WHERE id = '{L_Z}'") == uuid.UUID(L_X)

    # 7: settings + prompt
    value = cast(
        dict[str, Any],
        await db.scalar("SELECT value FROM settings WHERE key = 'labels.labelling'"),
    )
    assert value is not None
    assert value["version"] == 1 and value["max_labels_per_paper"] == 10
    assert value.get("guidance")
    prompt = {
        (int(r[0]), bool(r[1]))
        for r in await db.rows(
            "SELECT version, active FROM prompt_templates WHERE task = 'label_paper'"
        )
    }
    assert prompt == {(1, False), (2, True)}


async def _check_downgraded(db: Db) -> None:
    """The 0022 downgrade: one pool "Labels" holding every label, the old columns and indexes
    back, paper_pool_labelings recreated, the settings row and the v2 prompt row gone."""
    tables = {
        row[0]
        for row in await db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    assert "label_pools" in tables
    assert "paper_pool_labelings" in tables
    assert "paper_labelings" not in tables
    pools = await db.rows("SELECT id, name FROM label_pools")
    assert [(str(r[1])) for r in pools] == ["Labels"]
    pool_id = str(pools[0][0])
    assert (
        await db.scalar(
            "SELECT count(*) FROM labels WHERE pool_id IS NULL OR pool_id != :p", {"p": pool_id}
        )
        == 0
    )
    assert (
        await db.scalar(
            "SELECT count(*) FROM label_aliases WHERE pool_id IS NULL OR pool_id != :p",
            {"p": pool_id},
        )
        == 0
    )
    indexes = {
        row[0]
        for row in await db.rows(
            "SELECT indexname FROM pg_indexes WHERE schemaname = 'public' AND tablename IN "
            "('labels', 'label_aliases', 'label_pools')"
        )
    }
    assert {
        "uq_labels_pool_name",
        "ix_labels_pool_id",
        "uq_label_aliases_pool_alias",
        "uq_label_pools_name",
    } <= indexes
    assert "uq_labels_name" not in indexes
    # the labelling record went back to the pool-scoped table
    assert (
        await db.scalar("SELECT count(*) FROM paper_pool_labelings")
        == 0  # paper_labelings was empty
    )
    assert await db.scalar("SELECT count(*) FROM settings WHERE key = 'labels.labelling'") == 0
    prompt = {
        (int(r[0]), bool(r[1]))
        for r in await db.rows(
            "SELECT version, active FROM prompt_templates WHERE task = 'label_paper'"
        )
    }
    assert prompt == {(1, True)}
    # merges survived the round trip
    assert await db.scalar(f"SELECT merged_into FROM labels WHERE id = '{L_B}'") == uuid.UUID(L_A)


@pytest.mark.db
async def test_migration_0022_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_p1_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0021")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)

        # ------------------------------------------------------------- downgrade to 0021
        await _alembic(settings, db_name, "downgrade", "0021")
        await _check_downgraded(db)

        # ------------------------------------------------------------- upgrade again
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')
