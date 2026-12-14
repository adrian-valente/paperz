"""Migration 0012 tests: up/down/up on an empty database, and on a database that simulates an
**existing deployment at 0011** — migrated before the contracts gained the label/review values, so
its ``llm_task`` / ``setting_key`` enum types lack them and the seven label/review enum types do
not exist, then filled with a paper, a classification and settings rows (including a custom
``llm.models`` entry).

After ``upgrade 0012`` the new enum values, tables, indexes and seeded settings must exist and
``llm.models`` must keep custom entries; after ``downgrade 0011`` what 0012 created is gone
(added enum *values* cannot be removed — asserted and documented).

Runs alembic in subprocesses against throwaway databases it creates and drops itself.
"""

import asyncio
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

from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.labels import (
    DEFAULT_LABELS_TOP_K,
    LabelDedupThresholds,
    ReviewSchedule,
)
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL
from paperz.core.settings import Settings
from paperz.models.enums import PG_ENUMS

BACKEND_DIR = Path(__file__).resolve().parents[1]

T29_TABLES = {
    "label_pools",
    "labels",
    "label_aliases",
    "paper_labels",
    "paper_pool_labelings",
    "review_pages",
    "review_page_revisions",
    "review_build_runs",
}

NEW_ENUM_TYPES = (
    "label_created_by",
    "paper_label_source",
    "review_author",
    "review_trigger",
    "review_build_mode",
    "review_build_state",
    "analysis_substep",
)

SPRINT3_LLM_TASKS = {
    LlmTask.LABEL_PAPER,
    LlmTask.LABEL_DEDUP,
    LlmTask.REVIEW_UPDATE,
    LlmTask.REVIEW_NOTES,
    LlmTask.REVIEW_REBUILD,
}
SPRINT3_SETTING_KEYS = {
    SettingKey.REVIEWS_SCHEDULE,
    SettingKey.LABELS_DEDUP,
    SettingKey.LABELS_TOP_K,
}
LATER_SETTING_KEYS = {
    # Added to the contracts after 0012: a real database at 0011 never had it. 0012 adds every
    # contract value that is missing, in contract order, so the simulated 0011 state must not
    # contain it either (otherwise it would sit before the label/review keys).
    SettingKey.PDF_RESEARCH,
}

#: A real database at 0011/0017 never had the ``check_references`` ``llm_task`` value — 0018
#: adds it with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS``, so the simulated pre-0018 state must
#: not contain it either.
LATER_LLM_TASKS = {LlmTask.CHECK_REFERENCES}


class TempDb:
    """A throwaway database plus alembic/scalar helpers, like test_migrations.py's."""

    def __init__(self, settings: Settings) -> None:
        url = make_url(settings.database_url)
        self.admin_url = url.set(database="postgres").render_as_string(hide_password=False)
        self.name = f"paperz_t29_mig_{uuid.uuid4().hex[:12]}"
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
        """Run a statement in its own committed transaction (read back from other connections)."""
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
    created before the contract enum gained its later values): re-point every column of that
    type, then drop the old type and rename."""
    literals = ", ".join(repr(value) for value in keep_values)
    await db.execute(f"CREATE TYPE {type_name}__t29_old AS ENUM ({literals})")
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
            f'TYPE {type_name}__t29_old USING ("{column}"::text::{type_name}__t29_old)'
        )
    await db.execute(f"DROP TYPE {type_name}")
    await db.execute(f"ALTER TYPE {type_name}__t29_old RENAME TO {type_name}")


async def _assert_head_state(db: TempDb, *, custom_model_kept: bool) -> None:
    """Everything 0012 ships must exist once the database is at 0012 (later migrations, e.g.
    0013's prompt seeds, are tested by their own tasks)."""
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0012"
    assert await db.public_tables() >= T29_TABLES
    # The public enums match the current contracts exactly (new types + new enum values) — 0012
    # itself adds every contract value missing from llm_task / setting_key, so the shrunk
    # pre-0018 state is already restored by the time we assert here.
    # enum *membership* matches the contracts (order differs: values added later by ALTER TYPE
    # sort after the ones the type was created with)
    public = await db.public_enums()
    assert {name: sorted(values) for name, values in public.items()} == {
        name: sorted(values) for name, values in PG_ENUMS.items()
    }
    # Indexes: partial unique name indexes, the HNSW embedding index, label/paper lookups.
    indexes = {
        str(row[0]): row
        for row in await db.rows(
            "SELECT i.relname, ix.indisunique, ix.indpred IS NOT NULL, am.amname FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "JOIN pg_am am ON am.oid = i.relam "
            "WHERE n.nspname = 'public' "
            "AND t.relname IN ('labels', 'label_pools', 'label_aliases', 'paper_labels', "
            "'llm_usage')"
        )
    }
    assert indexes["uq_labels_pool_name"][1] and indexes["uq_labels_pool_name"][2]
    assert indexes["uq_label_pools_name"][1] and indexes["uq_label_pools_name"][2]
    assert (
        indexes["uq_label_aliases_pool_alias"][1] and not indexes["uq_label_aliases_pool_alias"][2]
    )
    assert indexes["ix_labels_embedding"][3] == "hnsw"
    assert "ix_paper_labels_label_id" in indexes and "ix_paper_labels_paper_id" in indexes
    assert "ix_llm_usage_label_id" in indexes
    # queue_items.analysis_substeps and the llm_usage.label_id FK (SET NULL).
    assert (
        await db.scalar(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'queue_items' "
            "AND column_name = 'analysis_substeps'"
        )
    ) == 1
    assert (
        await db.scalar(
            "SELECT confdeltype FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname = 'llm_usage' "
            "AND c.conname = 'fk_llm_usage_label_id_labels'"
        )
    ) in ("n", b"n")  # confdeltype 'n' = SET NULL (comes back as bytes via asyncpg)
    # Seeded label/review settings rows.
    assert (
        await db.scalar("SELECT value FROM settings WHERE key = 'reviews.schedule'::setting_key")
    ) == ReviewSchedule().model_dump()
    assert (
        await db.scalar("SELECT value FROM settings WHERE key = 'labels.dedup'::setting_key")
    ) == LabelDedupThresholds().model_dump()
    assert (
        await db.scalar("SELECT value FROM settings WHERE key = 'labels.top_k'::setting_key")
    ) == DEFAULT_LABELS_TOP_K
    # llm.models: merged, custom entries never overwritten.
    models = dict(
        await db.scalar("SELECT value FROM settings WHERE key = 'llm.models'::setting_key")
    )
    assert set(models) == {task.value for task in LlmTask}
    for task in LlmTask:
        if task is LlmTask.EMBED:
            assert models[task.value] == DEFAULT_EMBED_MODEL
        elif custom_model_kept and task is LlmTask.SUMMARIZE:
            assert models[task.value] == "custom/small-model"
        else:
            assert models[task.value] == DEFAULT_LLM_MODEL


async def _assert_0011_state(
    db: TempDb, *, custom_model_kept: bool, expected_max_parallel: int = 4
) -> None:
    """What 0012 created is gone at 0011; added enum values remain (they cannot be removed)."""
    assert await db.scalar("SELECT version_num FROM alembic_version") == "0011"
    assert not (T29_TABLES & await db.public_tables())
    assert (
        await db.scalar(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'queue_items' "
            "AND column_name = 'analysis_substeps'"
        )
    ) == 0
    assert (
        await db.scalar(
            "SELECT count(*) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = 'public' AND t.relname = 'llm_usage' "
            "AND c.conname = 'fk_llm_usage_label_id_labels'"
        )
    ) == 0
    for type_name in NEW_ENUM_TYPES:
        assert (
            await db.scalar(
                "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = :type_name",
                {"type_name": type_name},
            )
        ) == 0
    # The seeded label/review settings rows are gone; the user's own values survive.
    assert (
        await db.scalar(
            "SELECT count(*) FROM settings WHERE key IN ('reviews.schedule', 'labels.dedup', "
            "'labels.top_k')"
        )
    ) == 0
    assert (
        await db.scalar("SELECT value FROM settings WHERE key = 'llm.max_parallel'::setting_key")
    ) == expected_max_parallel
    models = dict(
        await db.scalar("SELECT value FROM settings WHERE key = 'llm.models'::setting_key")
    )
    if custom_model_kept:
        assert models[LlmTask.SUMMARIZE.value] == "custom/small-model"
    # ALTER TYPE values cannot be removed: llm_task still carries the label/review members.
    llm_task_values = (await db.public_enums())["llm_task"]
    assert {task.value for task in SPRINT3_LLM_TASKS} <= set(llm_task_values)


@pytest.mark.db
async def test_migration_0012_up_down_up_on_empty_database(settings: Settings) -> None:
    """upgrade 0012 → downgrade 0011 → upgrade 0012 on a throwaway database."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0012")
        await _assert_head_state(db, custom_model_kept=False)

        await db.alembic("downgrade", "0011")
        await _assert_0011_state(db, custom_model_kept=False)

        await db.alembic("upgrade", "0012")
        await _assert_head_state(db, custom_model_kept=False)
    finally:
        await db.drop()


@pytest.mark.db
async def test_migration_0012_on_live_like_0011_database(settings: Settings) -> None:
    """A database migrated to 0011 **before** the contracts gained the label/review values (its
    ``llm_task`` / ``setting_key`` types lack them and the label/review enum types do not exist),
    filled with a paper, a classification and settings rows (custom ``llm.models`` entry,
    custom ``llm.max_parallel``): after ``upgrade head`` the new enum values, tables, indexes and
    seeded settings exist and ``llm.models`` keeps the custom entries; downgrade 0011 drops what
    0012 created; upgrade head again restores it."""
    db = TempDb(settings)
    await db.create()
    try:
        await db.alembic("upgrade", "0011")
        assert await db.scalar("SELECT version_num FROM alembic_version") == "0011"

        # Simulate an existing deployment's enum state at 0011: drop the label/review types (0002
        # created them here from the current contracts; a real pre-0012 database never had them)
        # and shrink llm_task / setting_key to their pre-0012 values.
        await db.execute(
            "DROP TYPE IF EXISTS label_created_by, paper_label_source, review_author, "
            "review_trigger, review_build_mode, review_build_state, analysis_substep"
        )
        await _shrink_enum(
            db,
            "llm_task",
            [
                task.value
                for task in LlmTask
                if task not in SPRINT3_LLM_TASKS and task not in LATER_LLM_TASKS
            ],
        )
        await _shrink_enum(
            db,
            "setting_key",
            [
                key.value
                for key in SettingKey
                if key not in SPRINT3_SETTING_KEYS and key not in LATER_SETTING_KEYS
            ],
        )
        for type_name in ("llm_task", "setting_key"):
            values = (await db.public_enums())[type_name]
            assert not ({task.value for task in SPRINT3_LLM_TASKS} & set(values))
            assert not ({task.value for task in LATER_LLM_TASKS} & set(values))

        # Fill it like an existing database: a paper, a classification, and settings rows with a
        # custom model entry (the user changed summarize's model) and a custom max_parallel.
        await db.execute(
            "INSERT INTO papers (title, abstract, year, citation_key, status, pdf_status) "
            "VALUES ('Graph neural networks', 'We study ...', 2021, 'smith2021graph', "
            "'ready'::paper_status, 'found'::pdf_status)"
        )
        await db.execute(
            "INSERT INTO paper_types (key, name, description, summary_schema, "
            "summary_instructions, secondary_fields, active, version) "
            "VALUES ('custom_method', 'Custom method', 'A method paper', '{\"type\": \"object\"}', "
            "'Summarize as a method paper.', '{}', true, 1)"
        )
        await db.execute(
            "INSERT INTO paper_classifications (paper_id, primary_type_id, secondary_type_ids, "
            "confidence, rationale, source, model, prompt_version, paper_type_version, stale) "
            "SELECT p.id, t.id, '{}', 0.9, 'clearly a method paper', 'llm'::classification_source, "
            "'mistral/mistral-large-4', 'classify_type/v2', 1, false "
            "FROM papers p, paper_types t "
            "WHERE p.citation_key = 'smith2021graph' AND t.key = 'custom_method'"
        )
        await db.execute(
            "UPDATE settings SET value = CAST(:v AS jsonb) WHERE key = 'llm.models'::setting_key",
            {
                "v": (
                    '{"classify_type": "mistral/mistral-large-4", '
                    '"summarize": "custom/small-model", "embed": "mistral/mistral-embed"}'
                )
            },
        )
        await db.execute(
            "UPDATE settings SET value = '8'::jsonb WHERE key = 'llm.max_parallel'::setting_key"
        )
        assert (await db.scalar("SELECT count(*) FROM paper_classifications")) == 1

        # --- upgrade head: the existing-DB path (missing enum values + missing types + seeds) ---
        await db.alembic("upgrade", "0012")
        await _assert_head_state(db, custom_model_kept=True)
        # The pre-existing data is untouched.
        assert (
            await db.scalar("SELECT count(*) FROM papers WHERE citation_key = 'smith2021graph'")
        ) == 1
        assert (await db.scalar("SELECT count(*) FROM paper_classifications")) == 1
        assert (
            await db.scalar(
                "SELECT value FROM settings WHERE key = 'llm.max_parallel'::setting_key"
            )
        ) == 8

        # --- downgrade 0011: what 0012 created is dropped, custom values survive ---
        await db.alembic("downgrade", "0011")
        await _assert_0011_state(db, custom_model_kept=True, expected_max_parallel=8)
        assert (
            await db.scalar("SELECT count(*) FROM papers WHERE citation_key = 'smith2021graph'")
        ) == 1
        assert (await db.scalar("SELECT count(*) FROM paper_classifications")) == 1

        # --- upgrade head again ---
        await db.alembic("upgrade", "0012")
        await _assert_head_state(db, custom_model_kept=True)
        assert (await db.scalar("SELECT count(*) FROM paper_classifications")) == 1
    finally:
        await db.drop()
