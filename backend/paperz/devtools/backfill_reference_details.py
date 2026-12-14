"""Backfill the citation details of raw references (R3, follow-up round 2026-12-14): for every
parsed library paper, re-read the stored TEI from the blob store and fill the new
``citations.raw_volume`` / ``raw_first_page`` / ``raw_last_page`` columns (migration 0024) on the
matching raw edges, create the raw edges the old triage dropped, and mark ``pending`` the edges
that gained a usable citation key. **No GROBID, no network, no LLM** — the TEI is read from the
blob store and matched with the same code path the parse step uses
(:func:`paperz.pipeline.references.apply_grobid_references`, with the S2 side empty and no
pending checks recorded or superseded):

    python -m paperz.devtools.backfill_reference_details --dry-run [--paper ID] [--db-url URL]
    python -m paperz.devtools.backfill_reference_details --apply   [--paper ID] [--db-url URL]

The dry run executes the exact apply path inside a transaction that is rolled back, so its
counts are the actual changes and nothing is written; ``--apply`` commits. Nothing is enqueued and
no ``reference_checks`` row is recorded: the plan is computed from the GROBID side alone with
every LLM-check routing stripped, and ``supersede_pending=False`` keeps the existing pending
checks untouched.

Because the re-apply runs without S2's reference list and without the LLM checks, it would also
re-create raw edges for references those already handled: references paired with an S2 entry,
artifacts a check judged "not a reference", and the written side of a decided pair. So a raw edge
the re-apply creates is **kept only when its reference is one the year+venue triage rule now keeps**
(:func:`paperz.references.artifacts.kept_by_year_venue_rule`, the only triage change since those
parses); every other created edge is discarded before the transaction ends and counted as
``created_discarded``.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field, replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import BlobStore
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine
from paperz.core.settings import Settings, get_settings
from paperz.models.analysis import PaperText
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.parsing.tei import parse_tei
from paperz.pipeline.reference_resolution import edge_citation_key
from paperz.pipeline.references import (
    apply_grobid_references,
    normalize_parsed_reference,
    synthesize_raw_reference,
)
from paperz.references.artifacts import kept_by_year_venue_rule
from paperz.references.triage import Plan, plan_reconciliation

__all__ = ["BackfillReport", "PaperBackfill", "format_report", "main", "process_paper", "run"]


@dataclass
class PaperBackfill:
    """What the backfill did (or would do) for one parsed library paper."""

    paper_id: UUID
    title: str | None
    applied: bool
    parsed: bool = False
    """The paper has a stored TEI (else nothing happens)."""
    references: int = 0
    matched_edges: int = 0
    raw_edges_created: int = 0
    """Raw edges the old triage dropped and the current one keeps."""
    created_discarded: int = 0
    """Raw edges the re-apply created for references S2's list or the LLM checks already
    handled; discarded (see the module docstring)."""
    details_filled: int = 0
    """Raw edges that gained a volume / first page / last page value."""
    set_pending: int = 0
    """Raw edges that gained a usable citation key and were (would be) marked ``pending``."""
    samples: list[str] = field(default_factory=list)


@dataclass
class BackfillReport:
    """The whole pass over every parsed library paper."""

    applied: bool
    papers_scanned: int = 0
    papers_changed: int = 0
    papers: list[PaperBackfill] = field(default_factory=list)


async def _raw_details(session: AsyncSession, paper_id: UUID) -> dict[UUID, tuple[str | None, ...]]:
    """``{edge id: (raw_volume, raw_first_page, raw_last_page)}`` of the paper's raw edges."""
    rows = (
        (
            await session.execute(
                select(Citation).where(Citation.citing_id == paper_id, Citation.cited_id.is_(None))
            )
        )
        .scalars()
        .all()
    )
    return {row.id: (row.raw_volume, row.raw_first_page, row.raw_last_page) for row in rows}


async def process_paper(
    session: AsyncSession,
    blob_store: BlobStore,
    paper: Paper,
    *,
    apply: bool = True,
    sample_limit: int = 5,
) -> PaperBackfill:
    """Backfill one parsed library paper (see the module docstring). The apply path always
    runs; the caller commits (``--apply``) or rolls back (dry run), so dry-run counts are the
    actual changes. ``apply`` only labels the report."""
    report = PaperBackfill(paper_id=paper.id, title=paper.title, applied=apply)
    text_row = (
        await session.execute(select(PaperText).where(PaperText.paper_id == paper.id))
    ).scalar_one_or_none()
    if text_row is None or text_row.tei_storage_key is None:
        return report
    report.parsed = True
    tei_bytes = await blob_store.get(text_row.tei_storage_key)
    doc = parse_tei(tei_bytes.decode("utf-8"))
    report.references = len(doc.references)
    before = await _raw_details(session, paper.id)
    edge_ids_before = set(
        (await session.execute(select(Citation.id).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    # The plan from the GROBID side alone, with every LLM-check routing stripped: the backfill
    # records no new reference checks (and supersedes none).
    plan = plan_reconciliation(doc.references, [])
    plan = Plan(
        grobid=[replace(item, check=None) for item in plan.grobid],
        s2=[],
        pairs=plan.pairs,
    )
    stats = await apply_grobid_references(
        session, citing=paper, doc=doc, plan=plan, supersede_pending=False
    )
    report.matched_edges = stats.matched_edges
    # Keep only the created edges of references the year+venue rule now keeps; the others belong
    # to references S2's list or the LLM checks already handled (module docstring).
    rescued_raw: set[str] = set()
    for parsed in doc.references:
        ref = normalize_parsed_reference(parsed)
        raw_text = ref.raw or synthesize_raw_reference(ref)
        if raw_text and kept_by_year_venue_rule(ref):
            rescued_raw.add(raw_text)
    created = (
        (
            await session.execute(
                select(Citation).where(
                    Citation.citing_id == paper.id, Citation.id.notin_(edge_ids_before)
                )
            )
        )
        .scalars()
        .all()
    )
    for edge in created:
        if edge.cited_id is None and edge.raw_reference in rescued_raw:
            report.raw_edges_created += 1
        else:
            await session.delete(edge)
            report.created_discarded += 1
    await session.flush()
    after = await _raw_details(session, paper.id)
    report.details_filled = sum(
        1 for edge_id, details in after.items() if edge_id in before and before[edge_id] != details
    )
    # Edges that gained a usable citation key become pending for the reference-search job.
    rows = (
        (
            await session.execute(
                select(Citation).where(Citation.citing_id == paper.id, Citation.cited_id.is_(None))
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if row.search_status in (None, ReferenceSearchStatus.NOT_SEARCHABLE) and (
            edge_citation_key(row) is not None
        ):
            row.search_status = ReferenceSearchStatus.PENDING
            report.set_pending += 1
            if len(report.samples) < sample_limit:
                report.samples.append(
                    f"[pending] paper {paper.id} edge {row.id}: "
                    f"raw={row.raw_reference!r} venue={row.raw_venue!r} "
                    f"vol={row.raw_volume!r} pp={row.raw_first_page!r}-{row.raw_last_page!r}"
                )
    if report.raw_edges_created and len(report.samples) < sample_limit:
        report.samples.append(
            f"[created] paper {paper.id}: {report.raw_edges_created} raw edge(s) the old "
            "triage dropped"
        )
    await session.flush()
    return report


async def run(
    session: AsyncSession,
    blob_store: BlobStore,
    *,
    apply: bool = True,
    paper_id: UUID | None = None,
    sample_limit: int = 5,
) -> BackfillReport:
    """The whole pass over every parsed library paper (see the module docstring). The apply path
    always runs (the caller commits or rolls back); ``apply`` only labels the report."""
    report = BackfillReport(applied=apply)
    stmt = (
        select(Paper)
        .join(PaperText, PaperText.paper_id == Paper.id)
        .where(Paper.in_library.is_(True))
        .order_by(Paper.created_at)
    )
    if paper_id is not None:
        stmt = (
            select(Paper)
            .where(Paper.id == paper_id, Paper.in_library.is_(True))
            .join(PaperText, PaperText.paper_id == Paper.id)
        )
    papers = (await session.execute(stmt)).scalars().all()
    report.papers_scanned = len(papers)
    for paper in papers:
        paper_report = await process_paper(
            session, blob_store, paper, apply=apply, sample_limit=sample_limit
        )
        report.papers.append(paper_report)
        if (
            paper_report.details_filled
            or paper_report.raw_edges_created
            or paper_report.set_pending
        ):
            report.papers_changed += 1
    return report


def format_report(report: BackfillReport) -> str:
    """The human-readable dry-run/apply output."""
    total_filled = sum(p.details_filled for p in report.papers)
    total_created = sum(p.raw_edges_created for p in report.papers)
    total_discarded = sum(p.created_discarded for p in report.papers)
    total_pending = sum(p.set_pending for p in report.papers)
    total_refs = sum(p.references for p in report.papers)
    mode = "APPLY" if report.applied else "DRY RUN"
    lines = [
        f"backfill_reference_details ({mode}): {report.papers_scanned} parsed library "
        f"paper(s) scanned, {report.papers_changed} "
        + ("changed" if report.applied else "would change"),
        f"  references re-read from the stored TEI: {total_refs}",
        f"  raw edges with volume/pages filled:     {total_filled}",
        f"  raw edges created (old triage dropped): {total_created}",
        f"  re-created edges discarded (already handled by S2 or a check): {total_discarded}",
        f"  edges set pending (gained a citation key): {total_pending}",
    ]
    for paper in report.papers:
        if not (paper.details_filled or paper.raw_edges_created or paper.set_pending):
            continue
        lines.append(
            f"  paper {paper.paper_id} {paper.title!r}: {paper.references} ref(s), "
            f"{paper.details_filled} filled, {paper.raw_edges_created} created, "
            f"{paper.created_discarded} discarded, {paper.set_pending} set pending"
        )
        lines.extend(f"    {sample}" for sample in paper.samples)
    if not report.applied:
        lines.append("  (dry run: executed in a rolled-back transaction; nothing was written)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    blob_store = create_blob_store(settings)
    try:
        async with engine.connect() as conn:
            tr = await conn.begin()
            session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint")
            try:
                paper_id = UUID(args.paper) if args.paper else None
                report = await run(session, blob_store, apply=args.apply, paper_id=paper_id)
                if args.apply:
                    await tr.commit()
                else:
                    await tr.rollback()
            finally:
                await session.close()
        print(format_report(report))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", dest="apply", action="store_false", help="report only; nothing is written"
    )
    mode.add_argument("--apply", dest="apply", action="store_true", help="write the changes")
    parser.add_argument("--paper", default=None, help="one library paper id (default: all)")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
