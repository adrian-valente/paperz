"""R3: manual label pools ("My labels") — ``label_pools.auto_label`` (follow-up to sprint 3).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-02

Adds ``label_pools.auto_label boolean NOT NULL DEFAULT true`` (model
:class:`paperz.models.labels.LabelPool`). A pool with ``auto_label = false`` is a **manual
pool**: the LLM never labels it (the ``label`` sub-step and the ``pdf_search`` abstract hook skip
it, its labelling is always current, "Label existing papers" refuses it with 409) — only the
user puts its labels on papers. Changing the flag does not bump the pool ``version``; switching
a pool from auto to manual stops future labelling but keeps the existing rows.

Seeds one manual pool **"My labels"** (description ``"Labels you put on papers yourself; never
assigned automatically."``, ``auto_label = false``) when no pool with that name exists yet
(case-insensitive, archived pools included) — the migration is idempotent, so re-running it
never creates a second one. Existing pools keep ``auto_label = true`` (the server default
backfills them).

Downgrade drops the column and deletes the seeded pool **only when it is still empty** (no
``labels`` and no ``paper_pool_labelings`` rows, and still carrying the seeded name/description
with ``auto_label = false``): a pool the user filled is theirs and stays.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Name and description of the manual pool seeded by this migration.
SEEDED_POOL_NAME = "My labels"
SEEDED_POOL_DESCRIPTION = "Labels you put on papers yourself; never assigned automatically."


def _seeded_pool_exists(bind: sa.engine.Connection) -> bool:
    return (
        bind.execute(
            sa.text("SELECT 1 FROM label_pools WHERE lower(name) = :name LIMIT 1"),
            {"name": SEEDED_POOL_NAME.lower()},
        ).first()
        is not None
    )


def upgrade() -> None:
    bind = op.get_bind()
    op.add_column(
        "label_pools",
        sa.Column("auto_label", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    if not _seeded_pool_exists(bind):
        bind.execute(
            sa.text(
                "INSERT INTO label_pools (name, description, auto_label) "
                "VALUES (:name, :description, false)"
            ),
            {"name": SEEDED_POOL_NAME, "description": SEEDED_POOL_DESCRIPTION},
        )


def downgrade() -> None:
    bind = op.get_bind()
    # Delete the seeded pool only when it is still empty (nothing attached) and still the seeded
    # one (name + description + auto_label false) — a pool the user filled or edited stays.
    bind.execute(
        sa.text(
            "DELETE FROM label_pools p "
            "WHERE lower(p.name) = :name "
            "AND p.description = :description "
            "AND p.auto_label = false "
            "AND NOT EXISTS (SELECT 1 FROM labels l WHERE l.pool_id = p.id) "
            "AND NOT EXISTS (SELECT 1 FROM paper_pool_labelings pl WHERE pl.pool_id = p.id)"
        ),
        {"name": SEEDED_POOL_NAME.lower(), "description": SEEDED_POOL_DESCRIPTION},
    )
    op.drop_column("label_pools", "auto_label")
