"""Schema tests: the migrated database matches the models and the frozen contracts.

Read-only against the worktree's migrated test database, except the last test, which runs
upgrade → downgrade → upgrade against a **temporary database** it creates and drops itself.
"""

import asyncio
import os
import sys
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings
from paperz.models import Base
from paperz.models.enums import PG_ENUMS

EXPECTED_TABLES = {
    "users",
    "invites",
    "api_tokens",
    "user_paper_state",
    "papers",
    "paper_aliases",
    "authors",
    "paper_authors",
    "artifacts",
    "citations",
    "queue_items",
    "queue_state",
    "step_timings",
    "external_cache",
    "rate_limit_buckets",
    "settings",
    # 0007: parsing and analysis
    "paper_texts",
    "paper_sections",
    "chunks",
    "paper_types",
    "citation_types",
    "paper_classifications",
    "citation_classifications",
    "summaries",
    "prompt_templates",
    "llm_cache",
    "llm_usage",
    # 0012 + 0022: labels and review pages (pools removed by 0022)
    "labels",
    "label_aliases",
    "paper_labels",
    "paper_labelings",
    "review_pages",
    "review_page_revisions",
    "review_build_runs",
    # 0016: annotations
    "annotations",
}

BACKEND_DIR = Path(__file__).resolve().parents[1]


@pytest.mark.db
async def test_all_tables_exist(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    tables = set(result.scalars())
    assert tables >= EXPECTED_TABLES
    # The models and the migration agree on the table set (minus alembic's own table).
    assert {t for t in tables if t != "alembic_version"} == set(Base.metadata.tables)


@pytest.mark.db
async def test_columns_match_models(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text(
            "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name != 'alembic_version'"
        )
    )
    db_columns: dict[str, dict[str, bool]] = {}
    for row in result:
        db_columns.setdefault(str(row[0]), {})[str(row[1])] = row[2] == "YES"
    for table in Base.metadata.sorted_tables:
        expected = {column.name: column.nullable for column in table.columns}
        assert db_columns.get(table.name) == expected, f"columns of {table.name} differ"


@pytest.mark.db
async def test_indexes_match_models(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text(
            "SELECT t.relname AS table_name, i.relname AS index_name, ix.indisunique, "
            "       ix.indpred IS NOT NULL AS is_partial, am.amname, pg_get_indexdef(i.oid) AS def "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "JOIN pg_am am ON am.oid = i.relam "
            "WHERE n.nspname = 'public' AND t.relname != 'alembic_version'"
        )
    )
    # columns: table_name, index_name, indisunique, is_partial, amname, def
    db_indexes = {str(row[1]): row for row in result}
    expected: dict[str, bool] = {}  # index name -> unique?
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            assert index.name is not None
            expected[str(index.name)] = index.unique
        for constraint in table.constraints:
            if isinstance(constraint, (sa.UniqueConstraint, sa.PrimaryKeyConstraint)):
                assert constraint.name is not None
                expected[str(constraint.name)] = True
    assert set(db_indexes) == set(expected), "index set differs from the models"
    for name, unique in expected.items():
        assert db_indexes[name][2] == unique, name

    # The required partial unique indexes and the trigram index, explicitly.
    for name in (
        "uq_papers_doi",
        "uq_papers_arxiv_id",
        "uq_papers_s2_id",
        "uq_papers_pmid",
        "uq_papers_pmcid",
        "uq_queue_items_open_paper",
        "uq_citations_citing_cited",
    ):
        assert db_indexes[name][3], f"{name} must be partial"
    trgm = db_indexes["ix_papers_title_trgm"]
    assert trgm[4] == "gin"
    assert "gin_trgm_ops" in trgm[5]
    assert "lower" in trgm[5] and "title" in trgm[5]
    queue_order = db_indexes["ix_queue_items_state_priority_enqueued"][5]
    assert "priority DESC" in queue_order and "enqueued_at" in queue_order
    assert "ix_citations_cited_id" in db_indexes


@pytest.mark.db
async def test_pg_enum_values_match_contracts(db_session: AsyncSession) -> None:
    # Only paperz's own enums (public schema): migration 0005 also installs Procrastinate's
    # schema (with its own enum types) in the separate "procrastinate" Postgres schema.
    result = await db_session.execute(
        text(
            "SELECT t.typname, e.enumlabel FROM pg_enum e "
            "JOIN pg_type t ON t.oid = e.enumtypid "
            "JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' "
            "ORDER BY t.typname, e.enumsortorder"
        )
    )
    db_enums: dict[str, list[str]] = {}
    for row in result:
        db_enums.setdefault(str(row[0]), []).append(str(row[1]))
    # 0020 drops the exploration_run_state type; PG_ENUMS keeps it only so migration 0002 can
    # still create it on fresh databases.
    db_enums.pop("exploration_run_state", None)
    expected = {k: v for k, v in PG_ENUMS.items() if k != "exploration_run_state"}
    assert db_enums == expected


@pytest.mark.db
async def test_seed_rows(db_session: AsyncSession) -> None:
    from paperz.contracts.domain import LlmTask, SettingKey
    from paperz.contracts.labels import (
        DEFAULT_LABELS_TOP_K,
        LabelDedupThresholds,
        LabellingSettings,
        ReviewSchedule,
    )
    from paperz.contracts.sources import PdfResearchSchedule
    from paperz.models.ops import Setting

    state = (await db_session.execute(text("SELECT paused, concurrency FROM queue_state"))).one()
    assert (state.paused, state.concurrency) == (False, 1)
    settings = {
        row.key: row.value for row in (await db_session.execute(sa.select(Setting))).scalars()
    }
    chat_model = "mistral/mistral-large-4"
    assert settings == {
        SettingKey.QUEUE_CONCURRENCY: 1,
        # 0007: LLM settings
        SettingKey.LLM_MODELS: {
            task.value: chat_model for task in LlmTask if task is not LlmTask.EMBED
        }
        | {LlmTask.EMBED.value: "mistral/mistral-embed"},
        SettingKey.LLM_MAX_PARALLEL: 4,
        SettingKey.LLM_REQUESTS_PER_S: 1.0,
        SettingKey.LLM_PRICES: {},
        # 0012: labels and review pages
        SettingKey.REVIEWS_SCHEDULE: ReviewSchedule().model_dump(),
        SettingKey.LABELS_DEDUP: LabelDedupThresholds().model_dump(),
        SettingKey.LABELS_TOP_K: DEFAULT_LABELS_TOP_K,
        # 0022: the shared labelling configuration of the one label vocabulary
        SettingKey.LABELS_LABELLING: LabellingSettings().model_dump(),
        # 0017: the optional periodic PDF re-search, off by default
        SettingKey.PDF_RESEARCH: PdfResearchSchedule().model_dump(),
    }


@pytest.mark.db
async def test_migration_up_down_up_on_temporary_database(settings: Settings) -> None:
    """upgrade head → downgrade base → upgrade head on a throwaway database, then drop it."""
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    db_name = f"paperz_t1_mig_{uuid.uuid4().hex[:12]}"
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

    async def public_tables() -> set[str]:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                result = await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
                return set(result.scalars())
        finally:
            await engine.dispose()

    async def scalar(sql: str) -> object:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(text(sql))).scalar_one()
        finally:
            await engine.dispose()

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "head")
        assert await public_tables() >= EXPECTED_TABLES

        await alembic("downgrade", "base")
        # Only alembic's version table remains; all enum types are gone.
        assert await public_tables() == {"alembic_version"}
        enum_count = await scalar(
            "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typtype = 'e'"
        )
        assert enum_count == 0

        await alembic("upgrade", "head")
        assert await public_tables() >= EXPECTED_TABLES
        assert await scalar("SELECT count(*) FROM queue_state") == 1
        settings_count = await scalar(
            "SELECT count(*) FROM settings WHERE key = 'queue.concurrency'"
        )
        assert settings_count == 1  # the exploration.max_depth row is deleted by 0020
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
