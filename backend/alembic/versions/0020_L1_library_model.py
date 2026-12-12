"""L1 (sprint 6): the library model — ``is_seed`` becomes ``in_library``, references are
``unprocessed`` and never queued, exploration is removed.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-12

The library is the set of papers the user added; every other paper is a *reference* (created
from a reference list, never processed). This revision moves the data:

1. ``papers.is_seed`` is renamed to ``papers.in_library`` (there were no dedicated indexes on
   ``is_seed`` to rename — the only seed-named index, ``ix_exploration_runs_seed_paper_id``,
   goes away with the table below). New ``papers.metadata_fetched_at`` (timestamptz, NULL =
   the ``references`` step never fetched this paper's metadata). ``papers.min_depth`` is
   dropped.
   ``metadata_fetched_at`` is set to ``now()`` for every paper that already went through
   ``resolve`` — precisely: ``last_completed_step IS NOT NULL`` (some step completed, and the
   pipeline order means resolve ran first) **or** a status past the queue/resolve stages
   (``status NOT IN ('unprocessed', 'queued', 'resolving')``: pdf_search, needs_pdf, parsing,
   analyzing, fetching_references, ready, failed — including ``failed`` after a resolve
   attempt, which the plan counts as "after resolve"). Papers still ``queued``/``resolving``
   keep NULL: their own ``references`` step sets it when it runs.
2. Open queue items (``queued`` / ``running`` / ``parked`` / ``failed``) of papers **not** in
   the library are ``cancelled`` with a ``last_error`` saying why — references are never
   processed. (Step 4's "no open item" check below deliberately uses only the partial unique
   index's set, ``queued`` / ``running`` / ``parked``: a ``failed`` item never blocked a new
   enqueue, so it does not count as open there.)
3. Enum changes: ``paper_status`` value ``exploring`` is renamed to ``fetching_references`` and
   the value ``unprocessed`` is added (``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` inside an
   **autocommit block**, before it is used below — the approach 0012/0017 used);
   ``step_name`` value ``explore`` is renamed to ``references`` (keeping ``step_timings`` and
   ``last_completed_step`` history). On fresh databases 0002 already created the types from the
   live contracts (with the new values), so the renames/adds are guarded no-ops there.
4. Papers not in the library whose status is ``queued`` and that have **no open queue item**
   (after step 2 cancelled theirs) become ``unprocessed`` — the honest state of a reference
   that was never processed (previously such stubs sat in a misleading ``queued``).
5. ``queue_items.depth`` and ``queue_items.exploration_run_id`` are dropped (with the index and
   foreign key), the ``exploration_runs`` table and the ``exploration_run_state`` type are
   dropped, and the ``exploration.max_depth`` ``settings`` row is deleted.

Downgrade restores the old structure and renames the enum values back (best-effort on the data:
``unprocessed`` papers that are not in the library go back to ``queued``, the cancelled items
stay cancelled, ``metadata_fetched_at`` is lost, and the enum **values** ``unprocessed`` /
``fetching_references`` / ``references`` cannot be removed — PostgreSQL has no
``ALTER TYPE ... DROP VALUE`` — so the downgrade only renames the two renamed values back and
leaves the added one inert, the same rule 0017/0018 used).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: Statuses that mean a paper is still waiting for (or inside) its first resolve.
_PRE_RESOLVE_STATUSES = ("unprocessed", "queued", "resolving")

#: Queue-item states that count as open for the cancellation below: the partial unique index's
#: set (queued/running/parked) plus ``failed``, which the plan counts as open.
_CANCEL_STATES = ("queued", "running", "parked", "failed")

#: Queue-item states that count as open for step 4's "no open item" check — exactly the partial
#: unique index's set (a ``failed`` item never blocked a new enqueue).
_OPEN_ITEM_STATES = ("queued", "running", "parked")

CANCEL_REASON = (
    "cancelled by migration 0020: the paper is not in the library (references are never processed)"
)


def _existing_enum_values(bind: sa.engine.Connection, type_name: str) -> set[str]:
    return set(
        bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = :type_name"
            ),
            {"type_name": type_name},
        ).scalars()
    )


def _rename_enum_value(bind: sa.engine.Connection, type_name: str, old: str, new: str) -> None:
    """``ALTER TYPE ... RENAME VALUE old TO new``, only when ``old`` exists and ``new`` does not
    (fresh databases created the types from the live contracts, so they already have ``new``)."""
    existing = _existing_enum_values(bind, type_name)
    if old in existing and new not in existing:
        op.execute(f"ALTER TYPE {type_name} RENAME VALUE '{old}' TO '{new}'")


def _ensure_enum_values() -> None:
    """Add ``paper_status.unprocessed`` in an autocommit block so the data rules below can use
    it in the same revision (a value added by ``ALTER TYPE`` cannot be used before its
    transaction commits)."""
    context = op.get_context()
    bind = op.get_bind()
    if "unprocessed" not in _existing_enum_values(bind, "paper_status"):
        # ``BEFORE 'queued'`` keeps the sort order a fresh database gets from the live contracts.
        add = "ALTER TYPE paper_status ADD VALUE IF NOT EXISTS 'unprocessed' BEFORE 'queued'"
        if context.as_sql:  # offline mode: just emit the ALTER
            op.execute(add)
        else:
            with context.autocommit_block():
                op.execute(add)


def upgrade() -> None:
    bind = op.get_bind()
    # 3 (first, so the data rules below can use the new values): enum renames + the added value.
    _ensure_enum_values()
    _rename_enum_value(bind, "paper_status", "exploring", "fetching_references")
    _rename_enum_value(bind, "step_name", "explore", "references")

    # 1: papers — rename is_seed, add metadata_fetched_at, drop min_depth. The status default
    # becomes ``unprocessed`` (a new paper is a reference until the user adds it to the
    # library, which is what sets it to ``queued``).
    op.alter_column("papers", "is_seed", new_column_name="in_library")
    op.alter_column(
        "papers",
        "status",
        server_default=sa.text("'unprocessed'::paper_status"),
    )
    op.add_column("papers", sa.Column("metadata_fetched_at", TIMESTAMPTZ, nullable=True))
    op.execute(
        sa.text(
            "UPDATE papers SET metadata_fetched_at = now() "
            "WHERE last_completed_step IS NOT NULL "
            f"OR status NOT IN ({', '.join(repr(s) for s in _PRE_RESOLVE_STATUSES)})"
        )
    )
    op.drop_column("papers", "min_depth")

    # 2: cancel the open queue items of papers not in the library.
    op.execute(
        sa.text(
            "UPDATE queue_items SET state = 'cancelled', finished_at = now(), "
            "current_step = NULL, started_at = NULL, heartbeat_at = NULL, not_before = NULL, "
            f"last_error = '{CANCEL_REASON}' "
            f"WHERE state IN ({', '.join(repr(s) for s in _CANCEL_STATES)}) "
            "AND paper_id IN (SELECT id FROM papers WHERE in_library = false)"
        )
    )

    # 4: out-of-library papers still ``queued`` with no open item are references that were
    # never processed.
    op.execute(
        sa.text(
            "UPDATE papers SET status = 'unprocessed' "
            "WHERE in_library = false AND status = 'queued' "
            "AND NOT EXISTS (SELECT 1 FROM queue_items qi WHERE qi.paper_id = papers.id "
            f"AND qi.state IN ({', '.join(repr(s) for s in _OPEN_ITEM_STATES)}))"
        )
    )

    # 5: drop the exploration bookkeeping. The claim-order index goes before the ``depth``
    # column: PostgreSQL drops an index together with a column it uses, so dropping the column
    # first would make the explicit DROP INDEX fail.
    op.drop_index("ix_queue_items_exploration_run_id", table_name="queue_items")
    op.drop_constraint(
        "fk_queue_items_exploration_run_id_exploration_runs", "queue_items", type_="foreignkey"
    )
    op.drop_column("queue_items", "exploration_run_id")
    op.drop_index("ix_queue_items_state_priority_depth_enqueued", table_name="queue_items")
    op.drop_column("queue_items", "depth")
    op.create_index(
        "ix_queue_items_state_priority_enqueued",
        "queue_items",
        ["state", sa.text("priority DESC"), "enqueued_at"],
    )
    op.drop_table("exploration_runs")
    op.execute("DROP TYPE IF EXISTS exploration_run_state")
    op.execute("DELETE FROM settings WHERE key = 'exploration.max_depth'")


def downgrade() -> None:
    bind = op.get_bind()
    # Enum values back (the added ``unprocessed`` value cannot be removed; it stays, inert).
    _rename_enum_value(bind, "paper_status", "fetching_references", "exploring")
    _rename_enum_value(bind, "step_name", "references", "explore")
    # The ``setting_key`` value the re-seeded row needs (fresh databases created the type
    # without it); added in an autocommit block so the INSERT below can use it.
    context = op.get_context()
    if "exploration.max_depth" not in _existing_enum_values(bind, "setting_key"):
        if context.as_sql:
            op.execute("ALTER TYPE setting_key ADD VALUE IF NOT EXISTS 'exploration.max_depth'")
        else:
            with context.autocommit_block():
                op.execute("ALTER TYPE setting_key ADD VALUE IF NOT EXISTS 'exploration.max_depth'")

    # 5 (reversed): the exploration bookkeeping structure.
    op.execute(
        "CREATE TYPE exploration_run_state AS ENUM ('active', 'paused', 'cancelled', 'done')"
    )
    op.execute(
        sa.text(
            "CREATE TABLE exploration_runs ("
            "id uuid NOT NULL DEFAULT gen_random_uuid(), "
            "seed_paper_id uuid NOT NULL REFERENCES papers(id) ON DELETE CASCADE, "
            "max_depth integer NOT NULL, "
            "state exploration_run_state NOT NULL DEFAULT 'active'::exploration_run_state, "
            "counts jsonb NOT NULL DEFAULT '{}'::jsonb, "
            "started_at timestamptz NOT NULL DEFAULT now(), "
            "created_at timestamptz NOT NULL DEFAULT now(), "
            "updated_at timestamptz NOT NULL DEFAULT now(), "
            "CONSTRAINT pk_exploration_runs PRIMARY KEY (id))"
        )
    )
    op.create_index("ix_exploration_runs_seed_paper_id", "exploration_runs", ["seed_paper_id"])
    op.add_column(
        "queue_items",
        sa.Column(
            "exploration_run_id",
            sa.UUID(),
            sa.ForeignKey("exploration_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "queue_items", sa.Column("depth", sa.Integer(), nullable=False, server_default="0")
    )
    op.create_index("ix_queue_items_exploration_run_id", "queue_items", ["exploration_run_id"])
    op.create_index(
        "ix_queue_items_state_priority_depth_enqueued",
        "queue_items",
        ["state", sa.text("priority DESC"), "depth", "enqueued_at"],
    )
    op.drop_index("ix_queue_items_state_priority_enqueued", table_name="queue_items")
    op.execute(
        sa.text(
            "INSERT INTO settings (key, value, created_at, updated_at) "
            "VALUES ('exploration.max_depth', '1'::jsonb, now(), now()) "
            "ON CONFLICT (key) DO NOTHING"
        )
    )
    # 1/4 (best-effort data): in_library back to is_seed; out-of-library ``unprocessed`` papers
    # back to ``queued`` (the old misleading state); metadata_fetched_at is lost.
    op.execute(
        sa.text(
            "UPDATE papers SET status = 'queued' "
            "WHERE in_library = false AND status = 'unprocessed'"
        )
    )
    op.alter_column("papers", "in_library", new_column_name="is_seed")
    op.alter_column(
        "papers",
        "status",
        server_default=sa.text("'queued'::paper_status"),
    )
    op.drop_column("papers", "metadata_fetched_at")
    op.add_column(
        "papers", sa.Column("min_depth", sa.Integer(), nullable=False, server_default="0")
    )
