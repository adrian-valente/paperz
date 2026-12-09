"""R6 migration tests (0018): up/down/up on an empty database, and on a database that simulates
the **live instance at 0017** - migrated before R6 extended the contracts, so its ``llm_task`` /
``analysis_substep`` enum types lack the ``check_references`` value - then filled with a paper,
a citation and settings rows (including a custom ``llm.models`` entry).

After ``upgrade 0018`` the new enum values, the ``reference_checks`` table, the seeded
``check_references`` prompt row and the merged ``llm.models`` entry must exist, and custom
entries must be kept; after ``downgrade 0017`` what 0018 created is gone (added enum *values*
cannot be removed - asserted and documented).

Runs alembic in subprocesses against throwaway databases it creates and drops itself.
"""

import asyncio
import json
import os
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import DEFAULT_LLM_MODEL
from paperz.core.settings import Settings
from paperz.llm.defaults.references import CHECK_REFERENCES_TEMPLATE
from paperz.models.enums import PG_ENUMS

BACKEND_DIR = Path(__file__).resolve().parents[1]

R6_LLM_TASK = LlmTask.CHECK_REFERENCES.value
R6_SUBSTEP = AnalysisSubstepName.CHECK_REFERENCES.value


class TempDb:
    """A throwaway database plus alembic/scalar helpers, like
    test_migration_0012_labels_reviews.py's."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.name = f"paperz_r6_mig_{uuid.uuid4().hex[:12]}"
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

    async def public_tables(self) -> set[str]:
        return {
            str(row[0])
            for row in await self.rows(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
        }

    async def public_enums(self) -> dict[str, list[str]]:
        rows = await self.rows(
            "SELECT t.typname, e.enumlabel FROM pg_enum e "
            "JOIN pg_type t ON t.oid = e.enumtypid "
            "JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' "
            "ORDER BY t.typname, e.enumsortorder"
        )
        enums: dict[str, list[str]] = {}
        for type_name, label in rows:
            enums.setdefault(str(type_name), []).append(str(label))
        return enums


async def _shrink_enum(db: TempDb, type_name: str, keep_values: Sequence[str]) -> None:
    """Recreate a PG enum type with only ``keep_values`` (simulating a database whose type was
    created before R6 extended the contract enum)."""
    literals = ", ".join(repr(value) for value in keep_values)
    await db.execute(f"CREATE TYPE {type_name}__r6_old AS ENUM ({literals})")
    columns = await db.rows(
        "SELECT c.relname, a.attname FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_type t ON t.oid = a.atttypid "
        "WHERE n.nspname = 'public' AND t.typname = :type_name "
        "AND c.relkind IN ('r', 'p') "
        "AND a.attnum > 0 AND NOT a.attisdropped",
        {"type_name": type_name},
    )
    for table, column in columns:
        await db.execute(
            f'ALTER TABLE public."{table}" ALTER COLUMN "{column}" '
            f'TYPE {type_name}__r6_old USING ("{column}"::text::{type_name}__r6_old)'
        )
    await db.execute(f"DROP TYPE {type_name}")
    await db.execute(f"ALTER TYPE {type_name}__r6_old RENAME TO {type_name}")


async def _assert_0018_state(
    db: TempDb, *, custom_model_kept: bool, prompt_edited: bool = False
) -> None:
    """Everything 0018 ships must exist once the database is at 0018."""
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0018"
    assert "reference_checks" in await db.public_tables()
    enums = await db.public_enums()
    assert R6_LLM_TASK in enums["llm_task"]
    assert R6_SUBSTEP in enums["analysis_substep"]
    # the live contracts match at head (as sets: ALTER TYPE appends new values at the end, so
    # the sort order of an added value differs from the contract order)
    assert {k: sorted(v) for k, v in enums.items()} == {k: sorted(v) for k, v in PG_ENUMS.items()}
    # reference_checks columns + indexes
    columns = {
        str(row[0])
        for row in await db.rows(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'reference_checks'"
        )
    }
    assert columns >= {
        "id",
        "citing_id",
        "citation_id",
        "kind",
        "state",
        "item_key",
        "reference_json",
        "candidate_json",
        "verdict",
        "basis",
        "work_kind",
        "confidence",
        "reason",
        "model",
        "prompt_version",
        "decided_at",
        "created_at",
        "updated_at",
    }
    indexes = {
        str(row[0]): (row[1], row[2])
        for row in await db.rows(
            "SELECT i.relname, ix.indisunique, ix.indpred IS NOT NULL FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname = 'reference_checks'"
        )
    }
    assert indexes["uq_reference_checks_pending_item"] == (True, True)
    assert indexes["ix_reference_checks_citing_id"] == (False, False)
    # FKs: citing -> papers CASCADE, citation -> citations SET NULL
    fks = {
        str(row[0]): str(row[1])
        for row in await db.rows(
            "SELECT c.conname, c.confdeltype FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname = 'reference_checks' "
            "AND c.contype = 'f'"
        )
    }
    assert fks["fk_reference_checks_citing_id_papers"] in ("c", b"c", "b'c'")  # CASCADE
    assert fks["fk_reference_checks_citation_id_citations"] in ("n", b"n", "b'n'")  # SET NULL
    # the seeded check_references prompt row (active, version 3 - the R6c prompt, folded into
    # 0018 before it was ever deployed - shipped text)
    row = await db.rows(
        'SELECT version, system, "user", active FROM prompt_templates '
        "WHERE task = CAST(:task AS llm_task)",
        {"task": R6_LLM_TASK},
    )
    assert len(row) == 1
    version, system, user, active = row[0]
    assert version == 3 and active is True
    if prompt_edited:
        assert system == "user edited system" and user == "user edited user"
    else:
        assert system == CHECK_REFERENCES_TEMPLATE.system
        assert user == CHECK_REFERENCES_TEMPLATE.user
    # llm.models: merged - the new task got the default, custom entries kept
    models = dict(
        await db.scalar("SELECT value FROM settings WHERE key = 'llm.models'::setting_key")
    )
    assert models[R6_LLM_TASK] == DEFAULT_LLM_MODEL
    if custom_model_kept:
        assert models[LlmTask.SUMMARIZE.value] == "custom/small-model"


async def _assert_0017_state(db: TempDb, *, prompt_edited: bool = False) -> None:
    """What 0018 created is gone at 0017; added enum values remain (they cannot be removed)."""
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0017"
    assert "reference_checks" not in await db.public_tables()
    enums = await db.public_enums()
    assert R6_LLM_TASK in enums["llm_task"]  # ALTER TYPE values cannot be dropped
    assert R6_SUBSTEP in enums["analysis_substep"]
    # the seeded prompt row is gone (a user-edited row of the task stays)
    rows = await db.rows(
        "SELECT system FROM prompt_templates WHERE task = CAST(:task AS llm_task)",
        {"task": R6_LLM_TASK},
    )
    if prompt_edited:
        assert rows == [("user edited system",)]
    else:
        assert rows == []
    # llm.models keeps the merged entry (0018's downgrade does not touch the settings row -
    # the same rule 0012 used for the sprint-3 keys); it is inert at 0017
    models = dict(
        await db.scalar("SELECT value FROM settings WHERE key = 'llm.models'::setting_key")
    )
    assert models[R6_LLM_TASK] == DEFAULT_LLM_MODEL


@pytest.mark.db
async def test_migration_0018_up_down_up_on_empty_database(settings: Settings) -> None:
    """upgrade 0018 → downgrade 0017 → upgrade 0018 on a throwaway database."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0017")
        await db.alembic("upgrade", "0018")
        await _assert_0018_state(db, custom_model_kept=False)
        await db.alembic("downgrade", "0017")
        await _assert_0017_state(db)
        await db.alembic("upgrade", "0018")
        await _assert_0018_state(db, custom_model_kept=False)
    finally:
        await db.drop()


@pytest.mark.db
async def test_migration_0018_on_live_like_0017_database(settings: Settings) -> None:
    """A database migrated to 0017 **before** R6 extended the contracts (its ``llm_task`` /
    ``analysis_substep`` types lack ``check_references``), filled with a paper, a citation and
    settings rows (custom ``llm.models`` entry): after ``upgrade 0018`` the enum values, table,
    seeded prompt and merged ``llm.models`` entry exist and the custom entry is kept;
    downgrade 0017 drops what 0018 created; upgrade 0018 again restores it."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0017")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0017"
        # Simulate the live instance's enum state at 0017: shrink llm_task / analysis_substep to
        # their pre-R6 values.
        await _shrink_enum(
            db,
            "llm_task",
            [task.value for task in LlmTask if task is not LlmTask.CHECK_REFERENCES],
        )
        # queue_items.analysis_substeps (an array of the enum) would keep the old type alive:
        # drop the column for the simulation and re-add it after the upgrade
        await db.execute("ALTER TABLE queue_items DROP COLUMN analysis_substeps")
        await _shrink_enum(
            db,
            "analysis_substep",
            [s.value for s in AnalysisSubstepName if s is not AnalysisSubstepName.CHECK_REFERENCES],
        )
        for type_name in ("llm_task", "analysis_substep"):
            values = (await db.public_enums())[type_name]
            assert R6_LLM_TASK not in values and R6_SUBSTEP not in values

        # Fill it like the live database: papers + a citation edge, and a custom llm.models.
        await db.execute(
            "INSERT INTO papers (title, year, citation_key, status, pdf_status) "
            "VALUES ('Citing paper', 2024, 'cite2024', 'ready'::paper_status, "
            "'found'::pdf_status)"
        )
        await db.execute(
            "INSERT INTO papers (title, year, doi, status, pdf_status, discovered_from) "
            "SELECT 'Cited stub', 2020, '10.5555/stub', 'queued'::paper_status, "
            "'unknown'::pdf_status, p.id FROM papers p WHERE p.citation_key = 'cite2024'"
        )
        await db.execute(
            "INSERT INTO citations (citing_id, cited_id, raw_reference, sources, contexts) "
            "SELECT c.id, s.id, 'A stub reference', '{s2}', '{}' FROM papers c, papers s "
            "WHERE c.citation_key = 'cite2024' AND s.doi = '10.5555/stub'"
        )
        await db.execute(
            "UPDATE settings SET value = CAST(:v AS jsonb) WHERE key = 'llm.models'::setting_key",
            {
                "v": json.dumps(
                    {
                        "classify_type": "mistral/mistral-large-4",
                        "summarize": "custom/small-model",
                        "embed": "mistral/mistral-embed",
                    }
                )
            },
        )
        await db.alembic("upgrade", "0018")
        await db.execute("ALTER TABLE queue_items ADD COLUMN analysis_substeps analysis_substep[]")
        await _assert_0018_state(db, custom_model_kept=True, prompt_edited=False)
        # the user edits the seeded prompt; downgrade must not remove an edited row and the
        # re-upgrade must not overwrite it with the seed again
        await db.execute(
            "UPDATE prompt_templates SET system = 'user edited system', "
            "\"user\" = 'user edited user' "
            "WHERE task = CAST(:task AS llm_task) AND version = 3",
            {"task": R6_LLM_TASK},
        )

        await db.alembic("downgrade", "0017")
        await _assert_0017_state(db, prompt_edited=True)
        await db.alembic("upgrade", "0018")
        await _assert_0018_state(db, custom_model_kept=True, prompt_edited=True)
    finally:
        await db.drop()
