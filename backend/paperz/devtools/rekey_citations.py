"""Recompute placeholder citation keys of existing papers (R7), as a dry run or an apply.
**Never touches the network** — pure database work, safe to run against the live database by
hand:

    uv run python -m paperz.devtools.rekey_citations --dry-run [--db-url URL] [--sample N]
    uv run python -m paperz.devtools.rekey_citations --apply  [--db-url URL] [--sample N]

Why: before R7, a paper added by identifier got a *placeholder* key at add time (``anon`` +
``nd`` + ``paper`` + suffix, because it had no title/author/year yet) — e.g. ``anonndpaperbe``
for Clipstral. Keys were computed once and never recomputed, so 69 library papers kept
placeholder keys, and the add request could block on the citation-key unique index while the
worker's long transaction held uncommitted keys (the 2026-12-05 live hang).

What this tool does, for every paper that has a ``citation_key``:

1. **No keyable metadata** (neither title nor first author): the key is cleared to ``NULL``
   (the partial unique index allows it) and its ``[@key]`` citations are removed from current
   review pages and their revisions.
2. **Placeholder key, metadata now allows a real one**
   (:func:`~paperz.pipeline.citation_keys.is_placeholder_key`): the key is recomputed from the
   current title / first author / year with the next free suffix (``anonndpaperbe`` → e.g.
   ``valente2025clipstral``), and ``[@old]`` → ``[@new]`` is rewritten in current review pages
   and their revisions.
3. **Real key** (built from complete metadata): never touched — users cite it.

``--dry-run`` prints the counts and a sample of the renames and writes nothing; ``--apply``
writes (the CLI commits its own transaction; tests run inside their rolled-back test
transaction). Idempotent: after an apply, no placeholder keys remain, so a second run reports
zero changes. The integrator runs this on the live database (dry run first, then apply);
tests run it on the test database through :func:`rekey`.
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
from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.pipeline.citation_keys import (
    assignable_key,
    base_citation_key,
    is_placeholder_key,
    keyable_metadata,
    rewrite_review_citations,
)

__all__ = ["RekeyReport", "format_report", "main", "rekey"]


@dataclass
class RekeyReport:
    """What :func:`rekey` found (and, with ``applied=True``, changed)."""

    scanned: int = 0
    """Papers with a ``citation_key`` considered."""
    placeholders: int = 0
    """Keys that are placeholders (built while author/year/title was missing)."""
    renamed: int = 0
    """Placeholder keys recomputed to a different value (on apply)."""
    cleared: int = 0
    """Keys cleared to NULL because the paper has neither title nor first author (on apply)."""
    review_rows_rewritten: int = 0
    """Review-page / revision rows whose citations were rewritten (on apply)."""
    applied: bool = False
    samples: list[str] = field(default_factory=list)
    """Human-readable before -> after lines, capped at ``--sample``."""


async def rekey(session: AsyncSession, *, apply: bool, sample_limit: int = 10) -> RekeyReport:
    """Recompute every placeholder citation key whose paper now has metadata (see the module
    docstring). With ``apply=False`` nothing is written — the planned changes are only
    computed. With ``apply=True`` they are set on the rows and flushed to ``session`` (the
    caller commits — the CLI commits its own transaction, tests run inside their rolled-back
    test transaction). Never touches the network."""
    report = RekeyReport(applied=apply)
    papers = (
        (
            await session.execute(
                select(Paper).where(Paper.citation_key.is_not(None)).order_by(Paper.id)
            )
        )
        .scalars()
        .all()
    )
    report.scanned = len(papers)
    first_authors = dict(
        (
            await session.execute(
                select(PaperAuthor.paper_id, Author.name)
                .join(Author, Author.id == PaperAuthor.author_id)
                .where(PaperAuthor.position == 0)
            )
        ).all()
    )
    # All current keys, so recomputed keys never collide (including with keys of papers later
    # in the pass, which are still in the index until their own update lands).
    taken = {p.citation_key for p in papers if p.citation_key is not None}
    plans: list[tuple[Paper, str | None]] = []
    for paper in papers:
        key = paper.citation_key
        assert key is not None  # the query filters NULLs
        title, year = paper.title, paper.year
        first_author = first_authors.get(paper.id)
        if not keyable_metadata(title, first_author):
            report.placeholders += 1
            taken.discard(key)
            plans.append((paper, None))
            report.cleared += 1
            if len(report.samples) < sample_limit:
                report.samples.append(f"  paper {paper.id}: {key} -> NULL (no title and no author)")
            continue
        if not is_placeholder_key(key, title, first_author, year):
            continue  # a real key (built from complete metadata) never changes
        report.placeholders += 1
        taken.discard(key)
        new_key = assignable_key(taken, base_citation_key(title, first_author, year))
        taken.add(new_key)
        if new_key != key:
            plans.append((paper, new_key))
            report.renamed += 1
            if len(report.samples) < sample_limit:
                report.samples.append(f"  paper {paper.id}: {key} -> {new_key}")
    if apply:
        rewritten_rows: set[tuple[str, UUID]] = set()
        for paper, planned_key in plans:
            old_key = paper.citation_key
            paper.citation_key = planned_key
            if old_key is not None and old_key != planned_key:
                rewritten_rows |= await rewrite_review_citations(session, old_key, planned_key)
        report.review_rows_rewritten = len(rewritten_rows)
        await session.flush()
    return report


def format_report(report: RekeyReport) -> str:
    """The human-readable dry-run/apply output: counts plus the sample lines."""
    lines = [
        f"rekey_citations ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.scanned} keyed paper(s) scanned",
        f"  placeholder keys found:       {report.placeholders}",
        f"  keys to rename:               {report.renamed}",
        f"  keys to clear to NULL:        {report.cleared}",
        f"  review rows to rewrite:       {report.review_rows_rewritten}",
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
            report = await rekey(session, apply=args.apply, sample_limit=args.sample)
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
        "--db-url", default=None, help="database URL (default: settings / PAPERZ_DATABASE_URL)"
    )
    parser.add_argument(
        "--sample", type=int, default=10, help="number of sample lines to print (default 10)"
    )
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
