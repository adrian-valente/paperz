"""R3 (follow-up round 2026-12-14, citation details): the volume and page range of a raw
citation edge — ``citations.raw_volume`` / ``raw_first_page`` / ``raw_last_page``.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-14

Title-less references (PNAS-style bibliographies print no article titles, only authors, year,
journal, volume and pages) are matched by their **citation key** (first-author surname, year,
venue, volume/first page) in the periodic ``reference-search`` job. The written details were
dropped at parse time until now: GROBID puts them in ``biblScope`` elements, and paperz never
read them. This migration adds the three columns; there is **no data step** — the backfill
devtool ``python -m paperz.devtools.backfill_reference_details`` re-reads each library paper's
stored TEI (blob store, no GROBID, no network) and fills them on the matching raw edges.

Downgrade drops the three columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("citations", sa.Column("raw_volume", sa.Text(), nullable=True))
    op.add_column("citations", sa.Column("raw_first_page", sa.Text(), nullable=True))
    op.add_column("citations", sa.Column("raw_last_page", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("citations", "raw_last_page")
    op.drop_column("citations", "raw_first_page")
    op.drop_column("citations", "raw_volume")
