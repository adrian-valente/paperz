"""F1 (sprint 7, figure and table captions): the ``paper_figures`` table.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-16

Creates ``paper_figures`` (model ``paperz.models.figures.PaperFigure``): one row per
``<figure>`` / ``<figure type="table">`` of a parsed paper — ``paper_id`` (cascade), ``ordinal``,
``kind`` (``figure``/``table``, text with a check constraint), ``label``, ``caption``, ``page``,
``bbox`` jsonb (the union of the caption boxes on that page: ``{"page", "x", "y", "w", "h"}``),
timestamps; unique ``(paper_id, ordinal)``, index ``(paper_id, kind)``.

The parse step writes the rows (replacing the paper's set in the same transaction as its
sections); there is **no data step** — the backfill devtool
``python -m paperz.devtools.backfill_figures`` re-reads each library paper's stored TEI (blob
store, no GROBID, no network, no LLM) and fills the table.

Downgrade drops the table.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from paperz.models import NAMING_CONVENTION

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)

# Stub of the pre-existing table this migration references, so the foreign key resolves when
# the new table is created (never created from this metadata; see 0026).
sa.Table("papers", _metadata, sa.Column("id", sa.Uuid(), primary_key=True))

paper_figures = sa.Table(
    "paper_figures",
    _metadata,
    sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.func.gen_random_uuid()),
    sa.Column(
        "paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("ordinal", sa.Integer(), nullable=False),
    sa.Column("kind", sa.Text(), nullable=False),
    sa.Column("label", sa.Text(), nullable=True),
    sa.Column("caption", sa.Text(), nullable=True),
    sa.Column("page", sa.Integer(), nullable=True),
    sa.Column("bbox", postgresql.JSONB(), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
    sa.CheckConstraint("kind IN ('figure', 'table')", name="kind"),
    sa.Index("uq_paper_figures_paper_ordinal", "paper_id", "ordinal", unique=True),
    sa.Index("ix_paper_figures_paper_kind", "paper_id", "kind"),
)


def upgrade() -> None:
    paper_figures.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    paper_figures.drop(op.get_bind(), checkfirst=True)
