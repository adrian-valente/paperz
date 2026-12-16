"""Migration 0026 (C3, chat) upgrade/downgrade, tested both ways on a populated database.

Runs against a throwaway database (created and dropped here, like ``test_migration_0024.py``):
upgrade to 0025, seed pre-existing data (a user, a paper, a user-edited ``chat`` prompt row is
NOT seeded — instead a user-edited row of another task stays), then ``upgrade head`` (0026) and
check the four tables with their columns and indexes, the four enum types, the seeded ``chat``
prompt v1 (active, exactly once) and the ``chat`` entry merged into ``llm.models``; populate chat
rows; ``downgrade 0025`` and check the tables, the enum types and the prompt row are gone while
the pre-existing data survives; ``upgrade head`` again and re-check on the populated database
(the chat rows went away with the dropped tables, the prompt is re-seeded). All alembic runs are
subprocesses against the throwaway database.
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
from paperz.llm.defaults.chat import CHAT_TEMPLATE

BACKEND_DIR = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.db

USER = "a0000000-0000-4000-8000-000000000001"
PAPER = "b0000000-0000-4000-8000-000000000001"
CONVERSATION = "c0000000-0000-4000-8000-000000000001"
USER_MESSAGE = "d0000000-0000-4000-8000-000000000001"
ASSISTANT_MESSAGE = "d0000000-0000-4000-8000-000000000002"
TOOL_CALL = "e0000000-0000-4000-8000-000000000001"
PROPOSAL = "f0000000-0000-4000-8000-000000000001"

_SEED_SQL = f"""
INSERT INTO users (id, email, password_hash, name)
VALUES ('{USER}', 'mig0026@example.com', 'not-a-real-hash', 'Mig User');

INSERT INTO papers (id, title, in_library, status, pdf_status)
VALUES ('{PAPER}', 'paywalled paper', true, 'ready', 'found');
"""

_POPULATE_SQL = f"""
INSERT INTO chat_conversations
  (id, user_id, scope, paper_id, title, total_cost_usd, created_at, updated_at)
VALUES
  ('{CONVERSATION}', '{USER}', 'paper', '{PAPER}', 'Masking?', 0.002, now(), now());

INSERT INTO chat_messages
  (id, conversation_id, turn_id, role, content_md, status, citations, cost_usd,
   client_message_id, created_at)
VALUES
  ('{USER_MESSAGE}', '{CONVERSATION}', '{ASSISTANT_MESSAGE}', 'user', 'What ratio?',
   NULL, NULL, NULL, 'm-1', now()),
  ('{ASSISTANT_MESSAGE}', '{CONVERSATION}', '{ASSISTANT_MESSAGE}', 'assistant', '15%.',
   'completed', '{{"@bert, p. 4": {{}}}}'::jsonb, 0.002, NULL, now());

INSERT INTO chat_tool_calls
  (id, message_id, step, call_id, tool_name, arguments, result, evidence, is_error, label,
   summary, duration_ms, ordinal)
VALUES
  ('{TOOL_CALL}', '{ASSISTANT_MESSAGE}', 1, 'call-1', 'read_paper', '{{"pages": "4-6"}}'::jsonb,
   '{{"text": "..."}}'::jsonb, '[]'::jsonb, false, 'Read pp. 4-6', 'pp. 4-6', 87, 0);

INSERT INTO chat_proposals
  (id, conversation_id, message_id, turn_id, user_id, paper_id, mode, text, status,
   note_updated_at_snapshot, decided_at, created_at)
VALUES
  ('{PROPOSAL}', '{CONVERSATION}', '{ASSISTANT_MESSAGE}', '{ASSISTANT_MESSAGE}', '{USER}',
   '{PAPER}', 'append', 'Masking ratio: 15%.', 'pending', NULL, NULL, now());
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


CHAT_TABLES = {"chat_conversations", "chat_messages", "chat_tool_calls", "chat_proposals"}
CHAT_TYPES = {"chat_scope", "chat_turn_status", "chat_proposal_status", "chat_proposal_mode"}
CHAT_INDEXES = {
    "ix_chat_conversations_user_id_updated_at",
    "ix_chat_conversations_paper_id",
    "ix_chat_messages_conversation_id_created_at",
    "uq_chat_messages_conversation_id_client_message_id",
    "ix_chat_messages_turn_id",
    "ix_chat_messages_running_created_at",
    "ix_chat_tool_calls_message_id_step",
    "ix_chat_proposals_conversation_id",
    "ix_chat_proposals_paper_id",
    "ix_chat_proposals_message_id",
    "ix_chat_proposals_user_id",
}


async def _check_upgraded(db: Db) -> None:
    """Every rule of the 0026 upgrade, on the populated fixture."""
    tables = {
        row[0]
        for row in await db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    assert tables >= CHAT_TABLES
    types = {
        row[0]
        for row in await db.rows(
            "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typtype = 'e'"
        )
    }
    assert types >= CHAT_TYPES
    indexes = {
        row[0]
        for row in await db.rows(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'public' AND tablename LIKE 'chat%'"
        )
    }
    assert indexes >= CHAT_INDEXES
    # the unique idempotency index really is unique
    unique = await db.scalar(
        "SELECT indisunique FROM pg_index ix "
        "JOIN pg_class c ON c.oid = ix.indexrelid WHERE c.relname = "
        "'uq_chat_messages_conversation_id_client_message_id'"
    )
    assert unique is True
    # columns of the four tables (name -> nullable)
    columns: dict[str, set[str]] = {}
    for table, column, nullable in await db.rows(
        "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name LIKE 'chat\\_%' ESCAPE '\\'"
    ):
        columns.setdefault(str(table), set()).add(f"{column}:{'Y' if nullable == 'YES' else 'N'}")
    assert columns["chat_conversations"] == {
        "id:N",
        "user_id:N",
        "scope:N",
        "paper_id:Y",
        "title:N",
        "total_cost_usd:N",
        "created_at:N",
        "updated_at:N",
    }
    assert columns["chat_messages"] == {
        "id:N",
        "conversation_id:N",
        "turn_id:N",
        "role:N",
        "content_md:N",
        "status:Y",
        "citations:Y",
        "steps:Y",
        "step_count:Y",
        "tool_call_count:Y",
        "model:Y",
        "prompt_version:Y",
        "input_tokens:Y",
        "output_tokens:Y",
        "cost_usd:Y",
        "client_message_id:Y",
        "cancel_requested_at:Y",
        "created_at:N",
    }
    assert columns["chat_tool_calls"] == {
        "id:N",
        "message_id:N",
        "step:N",
        "call_id:N",
        "tool_name:N",
        "arguments:N",
        "result:N",
        "evidence:N",
        "is_error:N",
        "label:N",
        "summary:N",
        "duration_ms:N",
        "ordinal:N",
    }
    assert columns["chat_proposals"] == {
        "id:N",
        "conversation_id:N",
        "message_id:Y",
        "turn_id:N",
        "user_id:N",
        "paper_id:N",
        "mode:N",
        "text:N",
        "status:N",
        "note_updated_at_snapshot:Y",
        "decided_at:Y",
        "created_at:N",
    }
    # the seeded chat prompt v1: active, exactly one row, with the shipped text
    prompt = await db.rows(
        "SELECT version, system, \"user\", active FROM prompt_templates WHERE task = 'chat'"
    )
    assert prompt == [(1, CHAT_TEMPLATE.system, CHAT_TEMPLATE.user, True)]
    # the chat task merged into the stored llm.models setting; a custom entry survives
    models = cast(
        dict[str, Any],
        await db.scalar("SELECT value FROM settings WHERE key = CAST('llm.models' AS setting_key)"),
    )
    assert "chat" in models
    assert models.get("summarize") == "user/custom-model"


async def _check_populated(db: Db) -> None:
    """The rows inserted at head survive and read back."""
    assert (
        await db.scalar(
            "SELECT count(*) FROM chat_conversations WHERE id = :id", {"id": CONVERSATION}
        )
        == 1
    )
    rows = await db.rows(
        "SELECT role, content_md, status FROM chat_messages WHERE conversation_id = :c "
        "ORDER BY role",
        {"c": CONVERSATION},
    )
    assert rows == [("assistant", "15%.", "completed"), ("user", "What ratio?", None)]
    assert (
        await db.scalar("SELECT tool_name FROM chat_tool_calls WHERE id = :id", {"id": TOOL_CALL})
        == "read_paper"
    )
    assert (
        await db.scalar("SELECT mode FROM chat_proposals WHERE id = :id", {"id": PROPOSAL})
        == "append"
    )
    # deleting the paper sets the conversation's paper_id to NULL (the conversation survives)
    await db.exec(f"DELETE FROM papers WHERE id = '{PAPER}'")
    paper_id = await db.scalar(
        "SELECT paper_id FROM chat_conversations WHERE id = :id", {"id": CONVERSATION}
    )
    assert paper_id is None
    # ... and the proposal is gone (paper cascade)
    assert (
        await db.scalar("SELECT count(*) FROM chat_proposals WHERE id = :id", {"id": PROPOSAL}) == 0
    )
    await db.exec(
        f"INSERT INTO papers (id, title, in_library, status, pdf_status) "
        f"VALUES ('{PAPER}', 'paywalled paper', true, 'ready', 'found')"
    )


async def _check_downgraded(db: Db) -> None:
    """The 0026 downgrade drops the tables and enum types and deletes the seeded prompt row; the
    pre-existing data survives."""
    tables = {
        row[0]
        for row in await db.rows("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    }
    assert not (CHAT_TABLES & tables)
    types = {
        row[0]
        for row in await db.rows(
            "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
            "WHERE n.nspname = 'public' AND t.typtype = 'e'"
        )
    }
    assert not (CHAT_TYPES & types)
    assert await db.rows("SELECT 1 FROM prompt_templates WHERE task = 'chat'") == []
    # the pre-existing paper and user are intact
    assert (
        await db.scalar("SELECT title FROM papers WHERE id = :id", {"id": PAPER})
        == "paywalled paper"
    )
    assert (
        await db.scalar("SELECT email FROM users WHERE id = :id", {"id": USER})
        == "mig0026@example.com"
    )
    # the llm.models entry stays (documented: the same rule 0018 used)
    models = cast(
        dict[str, Any],
        await db.scalar("SELECT value FROM settings WHERE key = CAST('llm.models' AS setting_key)"),
    )
    assert "chat" in models


@pytest.mark.db
async def test_migration_0026_up_down_up(settings: Settings) -> None:
    db_name = f"paperz_c3_mig_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0025")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)
        # a user-customized llm.models entry (no chat key) must survive the upgrade's merge
        await db.exec(
            "UPDATE settings SET value = "
            '\'{"summarize": "user/custom-model"}\'::jsonb '
            "WHERE key = CAST('llm.models' AS setting_key)"
        )

        # ------------------------------------------------------------- upgrade to head
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)
        for statement in _POPULATE_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)
        await _check_populated(db)

        # ------------------------------------------------------------- downgrade to 0025
        await _alembic(settings, db_name, "downgrade", "0025")
        await _check_downgraded(db)

        # ------------------------------------------------------------- upgrade again (populated)
        await _alembic(settings, db_name, "upgrade", "head")
        await _check_upgraded(db)
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')


@pytest.mark.db
async def test_migration_0026_keeps_a_user_edited_chat_prompt(settings: Settings) -> None:
    """A user-edited ``chat`` row of the same (task, version) is never overwritten by the seed, and
    the downgrade leaves it alone (the delete matches the shipped text exactly)."""
    db_name = f"paperz_c3_mig_edit_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "0025")
        await db.exec(
            'INSERT INTO prompt_templates (task, version, system, "user", active) '
            "VALUES ('chat', 1, 'user-edited system', 'user-edited user', true)"
        )
        await _alembic(settings, db_name, "upgrade", "head")
        rows = await db.rows(
            "SELECT system, \"user\" FROM prompt_templates WHERE task = 'chat' AND version = 1"
        )
        assert rows == [
            ("user-edited system", "user-edited user")
        ]  # not overwritten, not duplicated
        await _alembic(settings, db_name, "downgrade", "0025")
        rows = await db.rows(
            "SELECT system, \"user\" FROM prompt_templates WHERE task = 'chat' AND version = 1"
        )
        assert rows == [("user-edited system", "user-edited user")]  # not deleted
        await _alembic(settings, db_name, "upgrade", "head")
        rows = await db.rows(
            "SELECT system, \"user\" FROM prompt_templates WHERE task = 'chat' AND version = 1"
        )
        assert rows == [
            ("user-edited system", "user-edited user")
        ]  # re-seed skips the existing row
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')


@pytest.mark.db
async def test_migration_0026_user_delete_cascades_the_chat(settings: Settings) -> None:
    """At head, deleting the user cascades their conversations, messages, tool calls and
    proposals (all user FKs are ``ON DELETE CASCADE``); the paper stays."""
    db_name = f"paperz_c3_mig_casc_{uuid.uuid4().hex[:12]}"
    await _admin(settings, f'CREATE DATABASE "{db_name}"')
    db = Db(settings, db_name)
    try:
        await _alembic(settings, db_name, "upgrade", "head")
        for statement in _SEED_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)
        for statement in _POPULATE_SQL.split(";"):
            if statement.strip():
                await db.exec(statement)
        await db.exec(f"DELETE FROM users WHERE id = '{USER}'")
        assert (
            await db.scalar(
                "SELECT count(*) FROM chat_conversations WHERE id = :id", {"id": CONVERSATION}
            )
            == 0
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM chat_messages WHERE conversation_id = :id",
                {"id": CONVERSATION},
            )
            == 0
        )
        assert (
            await db.scalar(
                "SELECT count(*) FROM chat_tool_calls WHERE id = :id", {"id": TOOL_CALL}
            )
            == 0
        )
        assert (
            await db.scalar("SELECT count(*) FROM chat_proposals WHERE id = :id", {"id": PROPOSAL})
            == 0
        )
        # the paper is untouched
        assert await db.scalar("SELECT count(*) FROM papers WHERE id = :id", {"id": PAPER}) == 1
    finally:
        await _admin(settings, f'DROP DATABASE "{db_name}" WITH (FORCE)')
