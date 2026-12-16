"""C3 (sprint 7, chat): the chat tables, their enum types and the ``chat`` prompt v1.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-15

Creates the four chat tables of ``paperz.models.chat`` (conversations, messages, tool calls,
proposals) with their indexes:

- ``chat_conversations``: user (cascade), scope, paper (``SET NULL``: deleting a paper keeps its
  conversations, with the paper missing), title, timestamps, ``total_cost_usd``; indexes
  ``(user_id, updated_at)`` and ``(paper_id)``.
- ``chat_messages``: conversation (cascade), ``turn_id``, role, ``content_md``, status,
  ``citations`` jsonb, model, ``prompt_version``, tokens, ``cost_usd``, ``client_message_id``,
  ``cancel_requested_at``, plus ``steps`` jsonb (per-step text/usage) and the finished turn's
  ``step_count`` / ``tool_call_count``;
  indexes ``(conversation_id, created_at)``, ``(turn_id)``, the partial
  ``(created_at) WHERE status = 'running'`` (the stale-turn sweep) and the unique
  ``(conversation_id, client_message_id)`` (Postgres treats NULLs as distinct, so the assistant
  rows of a turn do not collide).
- ``chat_tool_calls``: assistant message (cascade), step, ``call_id``, ``tool_name``, ``arguments``
  / ``result`` / ``evidence`` jsonb, ``is_error``, ``label``, ``summary``, ``duration_ms``; index
  ``(message_id, step)``.
- ``chat_proposals``: conversation, message, turn, user, paper (cascade), mode, text, status,
  ``note_updated_at_snapshot``, ``decided_at``; indexes ``(conversation_id)`` and ``(paper_id)``.

The four chat enum types (``chat_scope``, ``chat_turn_status``, ``chat_proposal_status``,
``chat_proposal_mode``, values from the frozen ``paperz.contracts.chat`` via ``PG_ENUMS``) are
created only when missing (a guarded ``DO`` block, the 0016 approach): on a fresh database 0002
already created them from the live ``PG_ENUMS``; on a database migrated before sprint 7 this
migration creates them.

Also seeds the ``chat`` system prompt v1 (``paperz.llm.defaults.chat.CHAT_TEMPLATES``) into
``prompt_templates`` as the active version-1 row, the way 0013/0018 seed theirs (a row is
inserted only when no row with the same ``(task, version)`` exists; existing rows, including
user-edited ones, are never touched), and adds the ``chat`` task to the stored ``llm.models``
setting when missing (the 0018 rule: never overwrite a user's entry).

Downgrade drops the four tables and the four enum types and deletes exactly the shipped prompt
rows (task + version + system + user text compared, so a user-edited row of the same
task/version is left alone). The ``llm.models`` entry merged by the upgrade is NOT removed (the
same rule 0018 used: a downgrade must not touch a settings row a later migration's downgrade rule
would otherwise expect intact); the enum types cannot be dropped once used, so they are dropped
only after their tables are.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import DEFAULT_LLM_MODEL
from paperz.llm.defaults.chat import CHAT_TEMPLATES
from paperz.llm.defaults.seed import chat_seed_rows, prompt_templates_table
from paperz.models import NAMING_CONVENTION
from paperz.models.enums import PG_ENUMS

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub definitions of the pre-existing tables this migration references, so the foreign keys
# resolve when the new tables are created. They are never created from this metadata (only the
# tables in ``TABLES`` below are); they just provide the referent column for the DDL.
for _existing_table in ("users", "papers"):
    sa.Table(_existing_table, _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

TIMESTAMPTZ = sa.DateTime(timezone=True)
JSONB = postgresql.JSONB()

#: The sprint-7 chat enum types (0002 creates them on fresh databases; here for pre-C3 databases).
NEW_ENUM_TYPES = ("chat_scope", "chat_turn_status", "chat_proposal_status", "chat_proposal_mode")


def _enum(name: str) -> postgresql.ENUM:
    """Reference to a PG enum type created in ``upgrade()`` (create_type=False)."""
    return postgresql.ENUM(*PG_ENUMS[name], name=name, create_type=False)


def _enum_default(enum_name: str, value: str) -> sa.TextClause:
    return sa.text(f"'{value}'::{enum_name}")


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid())


def _created_at() -> sa.Column:
    return sa.Column("created_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now())


chat_conversations = sa.Table(
    "chat_conversations",
    _metadata,
    _id(),
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column("scope", _enum("chat_scope"), nullable=False),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("title", sa.Text(), nullable=False, server_default=""),
    sa.Column("total_cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
    _created_at(),
    # ORM-level onupdate (the model's ``onupdate=func.now()``), like the other tables: Postgres has
    # no ON UPDATE clause, and the store also sets it explicitly on the writes that bump it.
    sa.Column("updated_at", TIMESTAMPTZ, nullable=False, server_default=sa.func.now()),
    sa.Index("ix_chat_conversations_user_id_updated_at", "user_id", "updated_at"),
    sa.Index("ix_chat_conversations_paper_id", "paper_id"),
)

chat_messages = sa.Table(
    "chat_messages",
    _metadata,
    _id(),
    sa.Column(
        "conversation_id",
        sa.Uuid(),
        sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("turn_id", sa.Uuid(), nullable=False),
    sa.Column("role", sa.Text(), nullable=False),
    sa.Column("content_md", sa.Text(), nullable=False),
    sa.Column("status", _enum("chat_turn_status"), nullable=True),
    sa.Column("citations", JSONB, nullable=True),
    sa.Column("steps", JSONB, nullable=True),
    sa.Column("step_count", sa.Integer(), nullable=True),
    sa.Column("tool_call_count", sa.Integer(), nullable=True),
    sa.Column("model", sa.Text(), nullable=True),
    sa.Column("prompt_version", sa.Text(), nullable=True),
    sa.Column("input_tokens", sa.Integer(), nullable=True),
    sa.Column("output_tokens", sa.Integer(), nullable=True),
    sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
    sa.Column("client_message_id", sa.Text(), nullable=True),
    sa.Column("cancel_requested_at", TIMESTAMPTZ, nullable=True),
    _created_at(),
    sa.Index("ix_chat_messages_conversation_id_created_at", "conversation_id", "created_at"),
    sa.Index(
        "uq_chat_messages_conversation_id_client_message_id",
        "conversation_id",
        "client_message_id",
        unique=True,
    ),
    sa.Index("ix_chat_messages_turn_id", "turn_id"),
    sa.Index(
        "ix_chat_messages_running_created_at",
        "created_at",
        postgresql_where=sa.text("status = 'running'::chat_turn_status"),
    ),
    sa.CheckConstraint("role IN ('user', 'assistant')", name="role_user_or_assistant"),
)

chat_tool_calls = sa.Table(
    "chat_tool_calls",
    _metadata,
    _id(),
    sa.Column(
        "message_id",
        sa.Uuid(),
        sa.ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("step", sa.Integer(), nullable=False),
    sa.Column("call_id", sa.String(64), nullable=False),
    sa.Column("tool_name", sa.Text(), nullable=False),
    sa.Column("arguments", JSONB, nullable=False),
    sa.Column("result", JSONB, nullable=False),
    sa.Column("evidence", JSONB, nullable=False),
    sa.Column("is_error", sa.Boolean(), nullable=False, server_default="false"),
    sa.Column("label", sa.Text(), nullable=False, server_default=""),
    sa.Column("summary", sa.Text(), nullable=False, server_default=""),
    sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("ordinal", sa.Integer(), nullable=False, server_default="0"),
    sa.Index("ix_chat_tool_calls_message_id_step", "message_id", "step"),
)

chat_proposals = sa.Table(
    "chat_proposals",
    _metadata,
    _id(),
    sa.Column(
        "conversation_id",
        sa.Uuid(),
        sa.ForeignKey("chat_conversations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column(
        "message_id",
        sa.Uuid(),
        sa.ForeignKey("chat_messages.id", ondelete="CASCADE"),
        nullable=True,
    ),
    sa.Column("turn_id", sa.Uuid(), nullable=False),
    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("mode", _enum("chat_proposal_mode"), nullable=False),
    sa.Column("text", sa.Text(), nullable=False),
    sa.Column(
        "status",
        _enum("chat_proposal_status"),
        nullable=False,
        server_default=_enum_default("chat_proposal_status", "pending"),
    ),
    sa.Column("note_updated_at_snapshot", TIMESTAMPTZ, nullable=True),
    sa.Column("decided_at", TIMESTAMPTZ, nullable=True),
    _created_at(),
    sa.Index("ix_chat_proposals_conversation_id", "conversation_id"),
    sa.Index("ix_chat_proposals_paper_id", "paper_id"),
    sa.Index("ix_chat_proposals_message_id", "message_id"),
    sa.Index("ix_chat_proposals_user_id", "user_id"),
)

#: Creation order; downgrade drops in reverse.
TABLES: list[sa.Table] = [chat_conversations, chat_messages, chat_tool_calls, chat_proposals]


def _create_enum_type(type_name: str) -> None:
    """Create a PG enum type only when missing (PostgreSQL has no ``CREATE TYPE IF NOT EXISTS``).

    A guarded ``DO`` block works both online and offline and inside a transaction, so the
    upgrade is safe on fresh databases (where 0002 already created the type from the live
    ``PG_ENUMS``) and on databases migrated before C3.
    """
    values = ", ".join(repr(value) for value in PG_ENUMS[type_name])
    op.execute(
        f"DO $$ BEGIN "
        f"IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
        f"WHERE n.nspname = 'public' AND t.typname = '{type_name}') THEN "
        f"CREATE TYPE {type_name} AS ENUM ({values}); "
        f"END IF; END $$;"
    )


def _seed_prompt_templates(bind: sa.engine.Connection) -> None:
    """Insert the active version-1 ``chat`` prompt rows when no row with the same (task, version)
    exists (a user-edited row of the task is never overwritten)."""
    rows = chat_seed_rows()
    tasks = [row["task"] for row in rows]
    versions = {int(row["version"]) for row in rows}
    existing = {
        (str(task), int(version))
        for task, version in bind.execute(
            sa.select(prompt_templates_table.c.task, prompt_templates_table.c.version).where(
                prompt_templates_table.c.task.in_(tasks),
                prompt_templates_table.c.version.in_(versions),
            )
        )
    }
    missing = [row for row in rows if (str(row["task"]), int(row["version"])) not in existing]
    if missing:
        op.bulk_insert(prompt_templates_table, missing)


def _merge_llm_models(bind: sa.engine.Connection) -> None:
    """Add the ``chat`` task to the stored ``llm.models`` JSON when missing, never overwriting an
    existing entry (the user may have changed models)."""
    key = LlmTask.CHAT.value
    row = bind.execute(
        sa.text("SELECT value FROM settings WHERE key = CAST('llm.models' AS setting_key)")
    ).first()
    if row is None:
        bind.execute(
            sa.text(
                "INSERT INTO settings (key, value) "
                "VALUES (CAST('llm.models' AS setting_key), CAST(:value AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"value": json.dumps({key: DEFAULT_LLM_MODEL})},
        )
        return
    current = dict(row[0]) if row[0] is not None else {}
    if key in current:
        return
    merged = {**current, key: DEFAULT_LLM_MODEL}
    bind.execute(
        sa.text(
            "UPDATE settings SET value = CAST(:value AS jsonb), updated_at = now() "
            "WHERE key = CAST('llm.models' AS setting_key)"
        ),
        {"value": json.dumps(merged)},
    )


def upgrade() -> None:
    bind = op.get_bind()
    # The chat enum types. On fresh databases 0002 already created them from the live PG_ENUMS;
    # the guard makes this a no-op there and creates them on databases migrated before C3.
    for type_name in NEW_ENUM_TYPES:
        _create_enum_type(type_name)

    for table in TABLES:
        table.create(bind, checkfirst=True)

    _seed_prompt_templates(bind)
    _merge_llm_models(bind)


def downgrade() -> None:
    bind = op.get_bind()
    # Delete exactly the shipped chat prompt rows (task + version + system + user text compared),
    # so a user-edited row of the same task/version is never removed.
    for template in CHAT_TEMPLATES:
        bind.execute(
            sa.text(
                "DELETE FROM prompt_templates "
                "WHERE task = CAST(:task AS llm_task) AND version = :version "
                'AND system = :system AND "user" = :user'
            ),
            {
                "task": template.task.value,
                "version": template.version,
                "system": template.system,
                "user": template.user,
            },
        )
    # NOTE: the llm.models entry merged by the upgrade is NOT removed (the same rule 0018 used).
    for table in reversed(TABLES):
        table.drop(bind, checkfirst=True)
    for type_name in NEW_ENUM_TYPES:
        op.execute(f"DROP TYPE IF EXISTS {type_name}")
