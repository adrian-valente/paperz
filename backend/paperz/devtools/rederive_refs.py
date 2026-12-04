"""Re-derive the raw-reference fields of existing citations with the sprint-4 rules (T42), as a
dry run or an apply. **Never touches the network** — pure database work, safe to run against the
live database by hand:

    uv run python -m paperz.devtools.rederive_refs --dry-run [--paper <uuid>] [--db-url URL]
    uv run python -m paperz.devtools.rederive_refs --apply  [--paper <uuid>] [--db-url URL]

What it recomputes, for every **raw** citation (``citations.cited_id IS NULL``; resolved edges are
untouched):

1. **Table fragments are dropped.** GROBID sometimes turned a table row into a ``biblStruct``;
   the parse step now drops those at parse time (``paperz.parsing.tei``), and this script removes
   the raw citations they already created: a raw citation with no authors, no year, no URL, whose
   title is empty or itself a table row (``looks_like_table_row``) and whose ``raw_reference``
   is a table row ("0.82 0.79 91.2") is deleted.
2. **An author list is no longer a title.** A stored ``raw_title`` that is an author list
   ("Bradley Efron, Robert J Tibshirani", see
   :func:`paperz.pipeline.references.looks_like_author_list`) is cleared and the names are kept
   as ``raw_authors`` (when that column is empty).
3. **NULL raw fields are backfilled** from ``raw_reference`` with the current
   :func:`~paperz.pipeline.reference_resolution.parse_raw_reference` (which never returns an
   author list as the title): ``raw_title`` (only when plausible), ``raw_year`` and
   ``raw_authors`` (from the recovered first author) are filled where still NULL.

``--dry-run`` prints the counts and a sample of what would change and writes nothing;
``--apply`` writes. With ``--paper <uuid>`` only that paper's citations are considered. The
integrator runs this on the live database after the sprint-4 merge (dry run first, then apply);
tests run it on the test database through :func:`rederive`.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.models.papers import Citation
from paperz.parsing.tei import looks_like_table_row
from paperz.pipeline.reference_resolution import (
    is_plausible_reference_title,
    parse_raw_reference,
)
from paperz.pipeline.references import (
    author_list_names,
    display_authors,
    looks_like_author_list,
)

__all__ = ["RecomputeReport", "format_report", "main", "rederive"]


@dataclass
class RecomputeReport:
    """What :func:`rederive` found (and, with ``applied=True``, changed)."""

    scanned: int = 0
    """Raw citations considered."""
    table_fragments: int = 0
    """Raw citations that are GROBID table fragments (deleted on apply)."""
    author_list_titles: int = 0
    """Raw citations whose stored ``raw_title`` was an author list (moved to ``raw_authors``)."""
    filled_title: int = 0
    filled_year: int = 0
    filled_authors: int = 0
    """NULL ``raw_*`` columns backfilled from ``raw_reference``."""
    applied: bool = False
    samples: list[str] = field(default_factory=list)
    """Human-readable before -> after lines, capped at ``--sample``."""


def _is_stored_table_fragment(edge: Citation) -> bool:
    """Whether a stored raw citation is a GROBID table fragment: no resolved edge, no authors,
    no year, no URL, a title that is empty or itself a table row, and a ``raw_reference`` that is
    a table row (mostly numbers and short tokens)."""
    if edge.cited_id is not None:
        return False
    if edge.raw_authors is not None or edge.raw_year is not None or edge.raw_url is not None:
        return False
    if edge.raw_title is not None and not looks_like_table_row(edge.raw_title):
        return False
    text = edge.raw_reference or edge.raw_title or ""
    return looks_like_table_row(text)


def _sample_line(edge: Citation, action: str, detail: str) -> str:
    return (
        f"  citation {edge.id} (paper {edge.citing_id}): {action}: {detail} "
        f"[raw_title={edge.raw_title!r} raw_year={edge.raw_year!r} "
        f"raw_authors={edge.raw_authors!r} raw={edge.raw_reference!r}]"
    )


async def rederive(
    session: AsyncSession,
    *,
    apply: bool,
    paper_id: UUID | None = None,
    sample_limit: int = 10,
) -> RecomputeReport:
    """Recompute the raw-reference fields of existing raw citations with the sprint-4 rules (see
    the module docstring). With ``apply=False`` nothing is written — not even in memory: the
    planned changes are only computed. With ``apply=True`` they are set on the rows and flushed to
    ``session`` (the caller commits — the CLI commits its own transaction, tests run inside their
    rolled-back test transaction). ``paper_id`` restricts the pass to one citing paper. Never
    touches the network."""
    report = RecomputeReport(applied=apply)
    stmt = (
        select(Citation)
        .where(Citation.cited_id.is_(None))
        .order_by(Citation.created_at, Citation.id)
    )
    if paper_id is not None:
        stmt = stmt.where(Citation.citing_id == paper_id)
    edges = (await session.execute(stmt)).scalars().all()
    report.scanned = len(edges)
    for edge in edges:
        if _is_stored_table_fragment(edge):
            report.table_fragments += 1
            if len(report.samples) < sample_limit:
                report.samples.append(_sample_line(edge, "DROP table fragment", ""))
            if apply:
                await session.delete(edge)
            continue
        # planned changes (computed first, applied only when apply=True)
        planned: dict[str, object] = {}
        action = "backfilled fields"
        detail = ""
        fields = parse_raw_reference(edge.raw_reference or "")
        if edge.raw_title is not None and looks_like_author_list(edge.raw_title):
            # an author list stored as the title: keep the names as authors; if the raw string
            # also carries the real title, that becomes the raw_title instead of None
            names = author_list_names(edge.raw_title)
            new_authors = edge.raw_authors
            if new_authors is None:
                new_authors = display_authors(names) if names else None
            real_title = (
                fields.title
                if fields.title is not None and is_plausible_reference_title(fields.title)
                else None
            )
            planned["raw_title"] = real_title
            if edge.raw_authors is None and new_authors is not None:
                planned["raw_authors"] = new_authors
            report.author_list_titles += 1
            action = "author list was the title"
            detail = f"raw_title -> {real_title!r}, raw_authors -> {new_authors!r}"
        if (
            "raw_title" not in planned
            and edge.raw_title is None
            and fields.title is not None
            and is_plausible_reference_title(fields.title)
        ):
            planned["raw_title"] = fields.title
            report.filled_title += 1
        if edge.raw_year is None and fields.year is not None:
            planned["raw_year"] = fields.year
            report.filled_year += 1
        if (
            "raw_authors" not in planned
            and edge.raw_authors is None
            and fields.first_author is not None
        ):
            planned["raw_authors"] = display_authors([fields.first_author])
            report.filled_authors += 1
        if planned:
            if len(report.samples) < sample_limit:
                report.samples.append(_sample_line(edge, action, detail))
            if apply:
                for column, value in planned.items():
                    setattr(edge, column, value)
    if apply:
        await session.flush()
    return report


def format_report(report: RecomputeReport) -> str:
    """The human-readable dry-run/apply output: counts plus the sample lines."""
    lines = [
        f"rederive_refs ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.scanned} raw citation(s) scanned",
        f"  table fragments to drop:      {report.table_fragments}",
        f"  author-list titles to fix:    {report.author_list_titles}",
        f"  raw_title backfilled:         {report.filled_title}",
        f"  raw_year backfilled:          {report.filled_year}",
        f"  raw_authors backfilled:       {report.filled_authors}",
    ]
    if report.samples:
        lines.append("  sample:")
        lines.extend(report.samples)
    if not report.applied:
        lines.append("  (dry run: nothing was written; re-run with --apply to write)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    try:
        async with sessionmaker() as session, session.begin():
            paper_id = UUID(args.paper) if args.paper else None
            report = await rederive(
                session, apply=args.apply, paper_id=paper_id, sample_limit=args.sample
            )
            # session.begin() commits on success when apply=True; the dry run writes nothing.
        print(format_report(report))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", dest="apply", action="store_false", help="report only, write nothing"
    )
    mode.add_argument("--apply", dest="apply", action="store_true", help="write the changes")
    parser.add_argument(
        "--paper", default=None, help="restrict to this citing paper's citations (uuid)"
    )
    parser.add_argument(
        "--db-url", default=None, help="database URL (default: settings / PAPERZ_DATABASE_URL)"
    )
    parser.add_argument(
        "--sample", type=int, default=10, help="number of sample lines to print (default 10)"
    )
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
