"""T48: sprint-4 maintenance fixes — review change summary and PDF re-search.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-04

Adds (sprint 4, planning/2026-12-04-sprint-4.md T48):

- ``review_page_revisions.change_summary`` (text, nullable): the LLM build's own 2-4 sentence
  summary of what the revision changed (``review_update`` / ``review_rebuild`` output), stored
  for LLM saves and shown in the revision list; ``NULL`` for human saves, restores and merges.
- ``papers.pdf_searched_at`` (timestamptz, nullable): when the ``pdf_search`` step last ran a
  search for the paper (set on every search, found or not). ``NULL`` means "searched before the
  column existed" — nothing is backfilled. It drives the Needs-PDF page's "last searched" column
  and the optional periodic re-search (``pdf.research``).
- The ``setting_key`` enum value ``pdf.research`` and its seeded ``settings`` row
  (``PdfResearchSchedule()`` = ``{"enabled": false, "interval_days": 30}`` — **off by default**: a
  found PDF triggers a parse and a paid analysis). On fresh databases 0002 already created the
  value from the live contracts; on databases migrated before T39 (e.g. the live instance) the
  type lacks it, so it is added with ``ALTER TYPE ... ADD VALUE IF NOT EXISTS`` inside an
  **autocommit block** before the seed (a value added by ``ALTER TYPE`` cannot be used before its
  transaction commits) — the same approach 0012 used for the sprint-3 keys.

Downgrade drops the two columns and deletes the seeded ``settings`` row only where it still carries
the seeded value (a user's own value is never removed). The ``setting_key`` **value** added by
``ALTER TYPE`` cannot be removed (PostgreSQL has no ``ALTER TYPE ... DROP VALUE``) and is left in
place, inert at 0015 — on fresh databases 0002 created it itself, so removing it would corrupt
0002's downgrade rule.
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.contracts.domain import SettingKey
from paperz.contracts.sources import PdfResearchSchedule

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TIMESTAMPTZ = sa.DateTime(timezone=True)

#: The one enum value this migration may need to add to the pre-existing ``setting_key`` type.
PDF_RESEARCH_KEY = SettingKey.PDF_RESEARCH.value

#: The seeded ``settings['pdf.research']`` value, as a JSON string (shape in
#: :mod:`paperz.contracts.sources`).
PDF_RESEARCH_SEED = json.dumps(PdfResearchSchedule().model_dump())


def _existing_enum_values(bind: sa.engine.Connection, type_name: str) -> set[str]:
    return set(
        bind.execute(
            sa.text(
                "SELECT e.enumlabel FROM pg_enum e "
                "JOIN pg_type t ON t.oid = e.enumtypid "
                "JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE n.nspname = 'public' AND t.typname = :type_name"
            ),
            {"type_name": type_name},
        ).scalars()
    )


def _ensure_pdf_research_value() -> None:
    """Add ``pdf.research`` to the ``setting_key`` enum when the database was migrated before T39
    (e.g. the live instance), in an autocommit block so the seed INSERTs after it can use the value
    in this migration's transaction. No-op on fresh databases (0002 created the value from the
    live contracts) and in offline mode."""
    context = op.get_context()
    if context.as_sql:  # offline mode: just emit the ALTER (IF NOT EXISTS)
        op.execute(f"ALTER TYPE setting_key ADD VALUE IF NOT EXISTS '{PDF_RESEARCH_KEY}'")
        return
    bind = op.get_bind()
    if PDF_RESEARCH_KEY in _existing_enum_values(bind, "setting_key"):
        return
    with context.autocommit_block():
        op.execute(f"ALTER TYPE setting_key ADD VALUE IF NOT EXISTS '{PDF_RESEARCH_KEY}'")


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_pdf_research_value()
    op.add_column(
        "review_page_revisions",
        sa.Column("change_summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "papers",
        sa.Column("pdf_searched_at", TIMESTAMPTZ, nullable=True),
    )
    # Seed the pdf.research settings row. ON CONFLICT DO NOTHING: a user's own value is never
    # overwritten.
    bind.execute(
        sa.text(
            "INSERT INTO settings (key, value) "
            "VALUES (CAST(:key AS setting_key), CAST(:value AS jsonb)) "
            "ON CONFLICT (key) DO NOTHING"
        ),
        {"key": PDF_RESEARCH_KEY, "value": PDF_RESEARCH_SEED},
    )


def downgrade() -> None:
    bind = op.get_bind()
    # Delete the seed only where the value is still the seeded one (0006/0007's rule: never a
    # user's own value). The setting_key enum value added by ALTER TYPE is NOT removed (enum
    # values cannot be dropped; on fresh databases 0002 created it itself).
    bind.execute(
        sa.text(
            "DELETE FROM settings "
            "WHERE key = CAST(:key AS setting_key) AND value = CAST(:value AS jsonb)"
        ),
        {"key": PDF_RESEARCH_KEY, "value": PDF_RESEARCH_SEED},
    )
    op.drop_column("papers", "pdf_searched_at")
    op.drop_column("review_page_revisions", "change_summary")
