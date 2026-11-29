"""T21a: ``papers.embedding_summary_version`` — which ``summaries`` version the paper embedding
was computed from (design §6.5e; review finding: no ``papers`` write before the last LLM call of
the ``analyze`` step).

The paper embedding is derived from title + abstract + the latest summary's tldr. Instead of the
summarize sub-step clearing ``papers.embedding`` mid-step (which locked the ``papers`` row across
the later sub-steps' slow LLM calls), the **embed** sub-step — the last one, writing after its own
LLM call — records the summary version it embedded. ``EmbedSubstep.is_current`` then compares the
stored version with the latest summary's version: a re-summarize bumps the version, so the
embedding is re-computed on the next run without any early ``papers`` write.

Revision ID: 0010
Revises: 0008
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# Chained after the current head 0008 (T17's seed migration; 0009 chains after 0007 and 0008
# after 0009, so 0008 is the head).
revision: str = "0010"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "papers",
        sa.Column("embedding_summary_version", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("papers", "embedding_summary_version")
