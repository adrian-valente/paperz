"""R1: structured fields on raw (unresolved) citations — ``citations.raw_title`` / ``raw_year`` /
``raw_authors`` / ``raw_venue`` / ``raw_url`` (follow-up R1, "show unresolved references by their
title, with a link"; design §4.3, §6.4).

An unresolved reference (``cited_id IS NULL``) previously showed only its ``raw_reference``
string. The new nullable columns carry the reference's structured fields so the paper page can
render the **title** (plus authors · year · venue) and link the reference's URL, falling back to
a title search when it has none:

- filled when a raw citation is created or updated (GROBID parse: title, authors, year, venue
  and the biblStruct's URL; id-less S2 reference: title, year, authors — see
  ``paperz.pipeline.references`` / ``paperz.pipeline.steps.resolve``);
- **backfilled here** for the raw rows that already exist: title / year / first author are
  parsed out of ``raw_reference`` with
  :func:`paperz.pipeline.reference_resolution.parse_raw_reference` — only when it yields a
  plausible title (:func:`~paperz.pipeline.reference_resolution.is_plausible_reference_title`),
  so junk fragments ("17-20 give, for every benchmark, ...") stay without a title — and the first
  http(s) URL in the raw string is extracted into ``raw_url``
  (:func:`~paperz.pipeline.reference_resolution.extract_url`). Resolved rows (``cited_id`` set)
  are not touched: the fields are ignored for them and the API falls back to the cited paper.

``downgrade`` drops the five columns (the backfill is not reversed — the columns are new, so
nothing is lost).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from paperz.pipeline.reference_resolution import (
    extract_url,
    is_plausible_reference_title,
    parse_raw_reference,
)
from paperz.pipeline.references import display_authors

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: The new ``citations`` columns, in add order (``raw_year`` is the only non-text one).
_RAW_COLUMNS: tuple[tuple[str, sa.types.TypeEngine], ...] = (
    ("raw_title", sa.Text()),
    ("raw_year", sa.Integer()),
    ("raw_authors", sa.Text()),
    ("raw_venue", sa.Text()),
    ("raw_url", sa.Text()),
)


def upgrade() -> None:
    for name, type_ in _RAW_COLUMNS:
        op.add_column("citations", sa.Column(name, type_, nullable=True))
    _backfill_raw_rows()


def downgrade() -> None:
    for name, _ in _RAW_COLUMNS:
        op.drop_column("citations", name)


def _backfill_raw_rows() -> None:
    """Backfill ``raw_title`` / ``raw_year`` / ``raw_authors`` / ``raw_url`` on the existing raw
    rows (``cited_id IS NULL`` with a ``raw_reference``) from the raw string itself. The title
    gate is :func:`~paperz.pipeline.reference_resolution.is_plausible_reference_title` (a junk
    fragment gets no title, but its URL — if any — is still extracted); the columns were just
    added, so every raw row's fields are NULL and are set in one executemany."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, raw_reference FROM citations "
            "WHERE cited_id IS NULL AND raw_reference IS NOT NULL"
        )
    ).mappings()
    updates: list[dict[str, object]] = []
    for row in rows:
        raw = row["raw_reference"] or ""
        fields = parse_raw_reference(raw)
        plausible = fields.title is not None and is_plausible_reference_title(fields.title)
        url = extract_url(raw)
        params: dict[str, object] = {
            "id": row["id"],
            # The columns were just added, so they are all NULL; set them unconditionally.
            "raw_title": fields.title if plausible else None,
            "raw_year": fields.year if plausible else None,
            "raw_authors": (
                display_authors([fields.first_author])
                if plausible and fields.first_author
                else None
            ),
            "raw_url": url,
        }
        if any(
            params[key] is not None for key in ("raw_title", "raw_year", "raw_authors", "raw_url")
        ):
            updates.append(params)
    if updates:
        bind.execute(
            sa.text(
                "UPDATE citations SET raw_title = :raw_title, raw_year = :raw_year, "
                "raw_authors = :raw_authors, raw_url = :raw_url WHERE id = :id"
            ),
            updates,
        )
