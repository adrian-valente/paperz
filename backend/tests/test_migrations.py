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

from paperz.contracts.domain import LlmTask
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
    """Migration 0006 moves ``exploration.max_depth`` 2 → 1 **only where it is still the
    seeded 2** (never a user's own value), and its downgrade restores 2 only where it is 1;
    migration 0020 (sprint 6) then deletes the row at head and restores it on downgrade.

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
        """The ``exploration.max_depth`` row's value, or None when the row is gone (0020+)."""
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return (
                    await conn.execute(
                        text("SELECT value FROM settings WHERE key = 'exploration.max_depth'")
                    )
                ).scalar_one_or_none()
        finally:
            await engine.dispose()

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "0005")  # 0002 seeded the row with 2
        assert await depth() == 2
        # A user's own value (3) survives upgrade and downgrade of 0006 untouched.
        await set_depth(3)
        await alembic("upgrade", "0006")
        assert await depth() == 3
        await alembic("downgrade", "0005")
        assert await depth() == 3
        # The seeded 2 becomes 1 on upgrade of 0006, and 1 goes back to 2 on downgrade.
        await set_depth(2)
        await alembic("upgrade", "0006")
        assert await depth() == 1
        await alembic("downgrade", "0005")
        assert await depth() == 2
        # Sprint 6 (0020) deletes the row at head and 0020's downgrade restores it.
        await alembic("upgrade", "head")
        assert await depth() is None
        await alembic("downgrade", "0019")
        assert await depth() == 1  # 0020's downgrade restores the seeded default
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')


@pytest.mark.db
async def test_migration_0007_up_down_up(settings: Settings) -> None:
    """Migration 0007 is reversible and seeds the LLM settings.

    Runs upgrade head → downgrade 0006 → upgrade head against a throwaway database (created and
    dropped here). The downgrade must remove the new tables, the ``papers`` embedding columns and
    the seeded ``llm.*`` settings rows — but only where the value is still the seeded one, so a
    user's own value survives (same rule as 0006).
    """
    url = make_url(settings.database_url)
    admin_url = url.set(database="postgres").render_as_string(hide_password=False)
    db_name = f"paperz_t14_mig_{uuid.uuid4().hex[:12]}"
    tmp_url = url.set(database=db_name).render_as_string(hide_password=False)
    env = {**os.environ, "PAPERZ_DATABASE_URL": tmp_url}

    s2_tables = {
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
    }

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

    async def scalar(sql: str, params: dict[str, object] | None = None) -> object:
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(text(sql), params or {})).scalar_one()
        finally:
            await engine.dispose()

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

    await admin(f'CREATE DATABASE "{db_name}"')
    try:
        await alembic("upgrade", "head")
        tables = await public_tables()
        assert tables >= s2_tables
        # papers.embedding / embedding_model columns and the HNSW index.
        assert (
            await scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name IN ('embedding', 'embedding_model')"
            )
            == 2
        )
        assert (
            await scalar(
                "SELECT am.amname FROM pg_index ix "
                "JOIN pg_class i ON i.oid = ix.indexrelid "
                "JOIN pg_class t ON t.oid = ix.indrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "JOIN pg_am am ON am.oid = i.relam "
                "WHERE n.nspname = 'public' AND t.relname = 'papers' "
                "AND i.relname = 'ix_papers_embedding'"
            )
            == "hnsw"
        )
        # The new enum types exist with the contract values.
        assert (
            await scalar(
                "SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typtype = 'e' "
                "AND t.typname IN ('section_kind', 'classification_source', 'llm_task')"
            )
            == 3
        )
        # Seeded LLM settings: 0007 seeds one model per ``LlmTask`` member that exists when it
        # runs (on a fresh database that includes the later label/review tasks).
        models = await scalar("SELECT value FROM settings WHERE key = 'llm.models'::setting_key")
        assert models == {
            task.value: "mistral/mistral-large-4" for task in LlmTask if task is not LlmTask.EMBED
        } | {"embed": "mistral/mistral-embed"}
        assert {
            "classify_type",
            "summarize",
            "summarize_section_notes",
            "classify_citations",
            "extract_artifacts",
        } <= set(models)
        assert (
            await scalar("SELECT value FROM settings WHERE key = 'llm.max_parallel'::setting_key")
            == 4
        )
        assert (
            await scalar("SELECT value FROM settings WHERE key = 'llm.requests_per_s'::setting_key")
            == 1.0
        )
        assert (
            await scalar("SELECT value FROM settings WHERE key = 'llm.prices'::setting_key") == {}
        )

        # A user's own value (8) survives the downgrade, like 0006's rule.
        engine = create_async_engine(tmp_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE settings SET value = '8'::jsonb "
                        "WHERE key = 'llm.max_parallel'::setting_key"
                    )
                )
        finally:
            await engine.dispose()

        await alembic("downgrade", "0006")
        tables = await public_tables()
        assert not (s2_tables & tables)
        assert (
            await scalar(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'papers' AND column_name IN ('embedding', 'embedding_model')"
            )
            == 0
        )
        assert (
            await scalar(
                "SELECT count(*) FROM settings "
                "WHERE key::text LIKE 'llm.%' AND key <> 'llm.max_parallel'::setting_key"
            )
            == 0
        )
        assert (
            await scalar("SELECT value FROM settings WHERE key = 'llm.max_parallel'::setting_key")
            == 8
        )

        await alembic("upgrade", "head")
        assert await public_tables() >= s2_tables
        assert (
            await scalar("SELECT value FROM settings WHERE key = 'llm.max_parallel'::setting_key")
            == 8
        )  # ON CONFLICT DO NOTHING: the user's value is not overwritten
        assert await scalar("SELECT count(*) FROM settings WHERE key::text LIKE 'llm.%'") == 4
    finally:
        await admin(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
