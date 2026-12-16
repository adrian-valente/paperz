"""Backfill the figure and table captions of parsed library papers (sprint 7, lane F1): for every
library paper with a stored TEI (``paper_texts.tei_storage_key``, read from the blob store),
parse the figures and **replace** the paper's ``paper_figures`` rows (migration 0027) with the
same code path the parse step uses (:func:`paperz.pipeline.steps.parse.replace_figures`).
**No GROBID, no network, no LLM** — the TEI is read from the blob store and parsed with
:func:`paperz.parsing.tei.parse_tei`:

    python -m paperz.devtools.backfill_figures [--apply] [--paper ID] [--db-url URL]

The dry run (the default) executes the exact apply path but rolls every paper's transaction
back, so its counts are the actual changes and nothing is written; ``--apply`` commits **per
paper** (one short transaction and session per paper, so a large library does not hold every
row and lock in one transaction). The pass is idempotent: a paper whose stored figures already
match the parsed ones is left untouched (and counted as unchanged), so a second run changes
nothing. A missing TEI blob is counted and skipped. A paper that **fails** (raises) is rolled
back, recorded in the report (paper id, error class and message), and the run continues with
the next paper; the exit code is 1 when any paper failed. The target database (host:port/dbname,
never the password) is printed before anything is done.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import BlobNotFound, BlobStore
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine
from paperz.core.settings import Settings, get_settings
from paperz.models.analysis import PaperText
from paperz.models.figures import PaperFigure
from paperz.models.papers import Paper
from paperz.parsing.tei import parse_tei
from paperz.pipeline.steps.parse import replace_figures

__all__ = [
    "BackfillReport",
    "PaperBackfill",
    "PaperFailure",
    "format_report",
    "main",
    "process_paper",
    "run",
]


@dataclass
class PaperBackfill:
    """What the backfill did (or would do) for one parsed library paper."""

    paper_id: UUID
    title: str | None
    applied: bool
    missing_blob: bool = False
    """The stored TEI blob is gone from the blob store: counted and skipped."""
    unparseable: bool = False
    """The stored TEI is not well-formed XML (cannot happen for a parse-step write): skipped."""
    figures: int = 0
    """Figures and tables parsed from the stored TEI."""
    written: int = 0
    """Rows actually written (0 when the stored figures already matched — idempotent rerun)."""
    changed: bool = False


@dataclass
class PaperFailure:
    """A paper whose backfill raised: its transaction was rolled back and the run continued."""

    paper_id: UUID
    error: str
    """The exception class name."""
    message: str


@dataclass
class BackfillReport:
    """The whole pass over every parsed library paper."""

    applied: bool
    papers_scanned: int = 0
    papers_changed: int = 0
    missing_blobs: int = 0
    unparseable: int = 0
    figures_written: int = 0
    errors: list[PaperFailure] = field(default_factory=list)
    """Papers that failed (rolled back, reported, skipped) — the run continues past them."""
    notes: list[str] = field(default_factory=list)
    """Reported conditions that are not changes: a ``--paper`` that is not a parsed library
    paper, an unknown paper id, …"""
    papers: list[PaperBackfill] = field(default_factory=list)


def _candidate_stmt(paper_id: UUID | None = None) -> Select[Any]:
    """The parsed library papers to scan (a stored TEI key), oldest first; ``paper_id``
    restricts to one paper."""
    stmt = (
        select(Paper)
        .join(PaperText, PaperText.paper_id == Paper.id)
        .where(Paper.in_library.is_(True), PaperText.tei_storage_key.is_not(None))
        .order_by(Paper.created_at)
    )
    if paper_id is not None:
        stmt = stmt.where(Paper.id == paper_id)
    return stmt


async def _stored_figure_tuples(session: AsyncSession, paper_id: UUID) -> list[tuple[object, ...]]:
    """The paper's current ``paper_figures`` rows as comparable tuples, in ordinal order."""
    rows = (
        (
            await session.execute(
                select(PaperFigure)
                .where(PaperFigure.paper_id == paper_id)
                .order_by(PaperFigure.ordinal, PaperFigure.id)
            )
        )
        .scalars()
        .all()
    )
    return [(row.ordinal, row.kind, row.label, row.caption, row.page, row.bbox) for row in rows]


async def process_paper(
    session: AsyncSession,
    blob_store: BlobStore,
    paper: Paper,
    *,
    apply: bool = True,
) -> PaperBackfill:
    """Backfill one parsed library paper (see the module docstring). The apply path always
    runs; the caller commits (``--apply``) or rolls back (dry run), so ``apply`` only labels the
    report."""
    report = PaperBackfill(paper_id=paper.id, title=paper.title, applied=apply)
    text_row = (
        await session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one_or_none()
    if text_row is None or text_row.tei_storage_key is None:
        return report
    try:
        tei_bytes = await blob_store.get(text_row.tei_storage_key)
    except BlobNotFound:
        report.missing_blob = True
        return report
    try:
        doc = parse_tei(tei_bytes.decode("utf-8"))
    except ValueError:
        report.unparseable = True
        return report
    report.figures = len(doc.figures)
    parsed_tuples = [
        (
            figure.ordinal,
            figure.kind,
            figure.label,
            figure.caption,
            figure.page,
            figure.bbox.model_dump() if figure.bbox is not None else None,
        )
        for figure in doc.figures
    ]
    if await _stored_figure_tuples(session, paper.id) == parsed_tuples:
        return report  # already backfilled (or written by the parse step): nothing to change
    report.written = await replace_figures(session, paper.id, doc.figures)
    report.changed = True
    return report


async def run(
    session: AsyncSession,
    blob_store: BlobStore,
    *,
    apply: bool = True,
    paper_id: UUID | None = None,
) -> BackfillReport:
    """The whole pass in ONE session/transaction (the caller commits or rolls back; used by the
    tests). The CLI (:func:`main`) instead commits per paper — see the module docstring."""
    report = BackfillReport(applied=apply)
    papers = (await session.execute(_candidate_stmt(paper_id))).scalars().all()
    report.papers_scanned = len(papers)
    for paper in papers:
        paper_report = await process_paper(session, blob_store, paper, apply=apply)
        report.papers.append(paper_report)
        report.missing_blobs += int(paper_report.missing_blob)
        report.unparseable += int(paper_report.unparseable)
        report.figures_written += paper_report.written
        if paper_report.changed:
            report.papers_changed += 1
    return report


def format_report(report: BackfillReport) -> str:
    """The human-readable dry-run/apply output."""
    mode = "APPLY" if report.applied else "DRY RUN"
    lines = [
        f"backfill_figures ({mode}): {report.papers_scanned} parsed library paper(s) scanned, "
        f"{report.papers_changed} " + ("changed" if report.applied else "would change"),
        f"  figures/tables written: {report.figures_written}",
        f"  missing TEI blobs (skipped): {report.missing_blobs}",
        f"  unparseable TEI (skipped): {report.unparseable}",
        f"  failed papers (rolled back, run continued): {len(report.errors)}",
    ]
    lines.extend(f"  note: {note}" for note in report.notes)
    lines.extend(
        f"  FAILED paper {failure.paper_id}: {failure.error}: {failure.message}"
        for failure in report.errors
    )
    for paper in report.papers:
        if not (paper.changed or paper.missing_blob or paper.unparseable):
            continue
        state = (
            "missing blob"
            if paper.missing_blob
            else "unparseable TEI"
            if paper.unparseable
            else f"{paper.written} figure(s) written"
        )
        lines.append(f"  paper {paper.paper_id} {paper.title!r}: {paper.figures} parsed, {state}")
    if not report.applied:
        lines.append("  (dry run: executed in rolled-back transactions; nothing was written)")
    return "\n".join(lines)


def _database_label(url: str) -> str:
    """``host:port/dbname`` of a database URL — never the password or the full URL."""
    parsed = make_url(url)
    port = parsed.port if parsed.port is not None else 5432
    return f"{parsed.host}:{port}/{parsed.database}"


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    # Print the target before doing anything (host:port/dbname only — never the password).
    mode = "APPLY (writing)" if args.apply else "DRY RUN (nothing is written)"
    print(f"backfill_figures: database {_database_label(settings.database_url)} — {mode}")
    if args.paper is not None:
        try:
            paper_id: UUID | None = UUID(args.paper)
        except ValueError:
            print(f"error: --paper {args.paper!r} is not a valid UUID", file=sys.stderr)
            return 2
    else:
        paper_id = None

    engine = create_engine(settings)
    blob_store = create_blob_store(settings)
    report = BackfillReport(applied=args.apply)
    try:
        async with AsyncSession(engine) as session:
            if paper_id is not None:
                paper = await session.get(Paper, paper_id)
                if paper is None:
                    report.notes.append(f"no paper with id {paper_id}")
                elif not paper.in_library:
                    report.notes.append(f"paper {paper_id} is not in the library; skipped")
                else:
                    tei_key = (
                        await session.execute(
                            select(PaperText.tei_storage_key).where(PaperText.paper_id == paper_id)
                        )
                    ).scalar_one_or_none()
                    if tei_key is None:
                        report.notes.append(f"library paper {paper_id} has no stored TEI; skipped")
            candidates = (await session.execute(_candidate_stmt(paper_id))).scalars().all()
        # One short transaction and session per paper: --apply commits each paper separately,
        # the dry run rolls each one back, and no session accumulates rows across papers. A
        # paper that raises is rolled back, recorded in the report, and the run continues.
        for paper in candidates:
            paper_id_current = paper.id
            paper_report: PaperBackfill | None = None
            async with AsyncSession(engine) as session:
                transaction = await session.begin()
                try:
                    current = await session.get(Paper, paper_id_current)
                    if current is None:
                        raise LookupError(f"paper {paper_id_current} disappeared mid-run")
                    paper_report = await process_paper(
                        session, blob_store, current, apply=args.apply
                    )
                    if args.apply:
                        await transaction.commit()
                    else:
                        await transaction.rollback()
                except Exception as exc:
                    await transaction.rollback()
                    report.errors.append(
                        PaperFailure(
                            paper_id=paper_id_current,
                            error=type(exc).__name__,
                            message=str(exc),
                        )
                    )
            report.papers_scanned += 1
            if paper_report is None:
                continue  # failed: rolled back and recorded above
            report.papers.append(paper_report)
            report.missing_blobs += int(paper_report.missing_blob)
            report.unparseable += int(paper_report.unparseable)
            report.figures_written += paper_report.written
            if paper_report.changed:
                report.papers_changed += 1
        print(format_report(report))
        return 1 if report.errors else 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--apply",
        action="store_true",
        help="write the changes, committing per paper (default: dry run — nothing is written)",
    )
    parser.add_argument("--paper", default=None, help="one library paper id (default: all)")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
