"""Resolve a library paper's raw (unresolved) references by hand — the ``reference-search``
job's code, run synchronously for selected papers. **Dry run makes no network call**:

    python -m paperz.devtools.resolve_references --dry-run [--paper ID] [--db-url URL]
    python -m paperz.devtools.resolve_references --apply   [--paper ID] [--limit N] [--db-url URL]

- **``--dry-run``** reports, per library paper (all of them, or ``--paper``): how many edges are
  linked, how many are raw by search status (``pending`` / ``no_match`` / ``web`` /
  ``not_searchable`` / NULL), how many of the pending edges carry an identifier (arXiv/DOI/PMID/
  PMCID in the link or text — the identifier stage resolves those first), how many pending edges
  carry a usable **citation key** (first-author surname + year + venue + volume or first page — the
  key match resolves those), and how many raw edges are web references by the **current** rules.
  No source is called.
- **``--apply``** runs the job's per-paper code
  (:func:`paperz.queue.reference_search.process_citing_paper`) synchronously for the selected
  papers: raw edges of library papers with a NULL status are marked ``pending`` first, then the
  identifier stage, reclassification and the searches run (title search, then the batched
  citation-key match) with ``--limit`` as the search budget (default :data:`DEFAULT_LIMIT`) and
  **no time budget**. It prints the before/after counts per paper, and stops cleanly when a
  source is unavailable ("N still pending; the job continues" on the next periodic run).
  Network: the app's normal source clients (cache, rate limit, retry, circuit breaker all apply),
  like ``backfill_reference_metadata``. The apply run holds the job's advisory lock
  (:data:`~paperz.queue.reference_search.REFERENCE_SEARCH_LOCK_KEY`) for its whole duration: it
  waits for a running job run to finish, and the periodic runs skip while it works, so the two
  never process the same references at once.
"""

import argparse
import asyncio
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.repos import CacheRepo
from paperz.contracts.sources import SourceClient
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.http import utcnow
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.core.source_usage import PgSourceUsageRecorder
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.pipeline.reference_resolution import (
    SearchBudget,
    edge_citation_key,
    edge_identifiers,
    extract_url,
)
from paperz.queue.events import PgEventPublisher
from paperz.queue.reference_search import (
    REFERENCE_SEARCH_LOCK_KEY,
    KeyEdge,
    ReferenceSearchStats,
    StopRun,
    mark_library_raw_edges_pending,
    process_citing_paper,
    run_key_matches,
)
from paperz.references.web import is_web_reference
from paperz.sources import build_sources

__all__ = [
    "DEFAULT_LIMIT",
    "PaperReport",
    "apply_run",
    "dry_run_report",
    "format_report",
    "main",
]

#: Default ``--limit``: the search budget of an ``--apply`` run (real source queries).
DEFAULT_LIMIT = 500


@dataclass
class PaperReport:
    """One library paper's reference state (before, and after an apply run)."""

    paper_id: UUID
    title: str | None
    linked: int = 0
    raw_by_status: Counter[str] = field(default_factory=Counter)
    pending_with_identifier: int = 0
    pending_with_key: int = 0
    web_by_current_rules: int = 0
    after: "PaperReport | None" = None


async def _library_papers(session: AsyncSession, paper_id: UUID | None) -> list[Paper]:
    stmt = select(Paper).where(Paper.in_library.is_(True)).order_by(Paper.created_at.desc())
    if paper_id is not None:
        stmt = stmt.where(Paper.id == paper_id)
    return list((await session.execute(stmt)).scalars().all())


async def _paper_report(session: AsyncSession, paper: Paper) -> PaperReport:
    """The report numbers of one paper: linked edges, raw edges by status, pending edges that
    carry an identifier, pending edges that carry a usable citation key, and raw edges that are
    web references by the current rules. Pure database reads + pure classification — no
    network."""
    report = PaperReport(paper_id=paper.id, title=paper.title)
    rows = (
        (await session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    for row in rows:
        if row.cited_id is not None:
            report.linked += 1
            continue
        status = row.search_status.value if row.search_status is not None else "null"
        report.raw_by_status[status] += 1
        if row.search_status == ReferenceSearchStatus.PENDING:
            if not edge_identifiers(row).is_empty():
                report.pending_with_identifier += 1
            if edge_citation_key(row) is not None:
                report.pending_with_key += 1
        url = row.raw_url or (extract_url(row.raw_reference or "") if row.raw_reference else None)
        if url is not None and is_web_reference(url):
            report.web_by_current_rules += 1
    return report


async def dry_run_report(
    session: AsyncSession, *, paper_id: UUID | None = None
) -> list[PaperReport]:
    """Per library paper: the reference-state report (see the module docstring). No network."""
    return [
        await _paper_report(session, paper) for paper in await _library_papers(session, paper_id)
    ]


async def _pending_edges(session: AsyncSession, paper_id: UUID) -> list[Citation]:
    return list(
        (
            await session.execute(
                select(Citation)
                .where(
                    Citation.citing_id == paper_id,
                    Citation.cited_id.is_(None),
                    Citation.search_status == ReferenceSearchStatus.PENDING,
                )
                .order_by(Citation.created_at, Citation.id)
            )
        )
        .scalars()
        .all()
    )


async def apply_run(
    session: AsyncSession,
    *,
    clients: dict[SourceName, SourceClient],
    cache: CacheRepo,
    paper_id: UUID | None = None,
    limit: int = DEFAULT_LIMIT,
    now: Callable[[], datetime] = utcnow,
) -> list[tuple[PaperReport, PaperReport | None, str | None]]:
    """Run the reference-search job's code for the selected library papers, synchronously: mark
    their NULL-status raw edges ``pending`` first, then process each paper with ``limit`` as the
    search budget and no time budget. Returns ``(before, after, note)`` per paper — ``after`` is
    ``None`` when the run stopped cleanly (S2 unavailable): the note then says the edges are
    still pending and the periodic job continues."""
    papers = await _library_papers(session, paper_id)
    # The run commits per paper; expired ORM objects would lazy-load in async context.
    expire_on_commit = session.sync_session.expire_on_commit
    session.sync_session.expire_on_commit = False
    try:
        return await _apply_run(
            session,
            papers=papers,
            paper_id=paper_id,
            clients=clients,
            cache=cache,
            limit=limit,
            now=now,
        )
    finally:
        session.sync_session.expire_on_commit = expire_on_commit


async def _apply_run(
    session: AsyncSession,
    *,
    papers: list[Paper],
    paper_id: UUID | None,
    clients: dict[SourceName, SourceClient],
    cache: CacheRepo,
    limit: int,
    now: Callable[[], datetime],
) -> list[tuple[PaperReport, PaperReport | None, str | None]]:
    befores = {paper.id: await _paper_report(session, paper) for paper in papers}
    await mark_library_raw_edges_pending(session, paper_id=paper_id)
    await session.commit()
    results: list[tuple[PaperReport, PaperReport | None, str | None]] = []
    key_edges: list[KeyEdge] = []
    for paper in papers:
        before = befores[paper.id]
        stats = ReferenceSearchStats()
        budget = SearchBudget(max_queries=limit, deadline=None, now=now)
        edges = await _pending_edges(session, paper.id)
        note: str | None = None
        try:
            await process_citing_paper(
                session,
                citing=paper,
                edges=edges,
                clients=clients,
                cache=cache,
                publish=PgEventPublisher(session),
                budget=budget,
                now=now,
                stats=stats,
                key_edges=key_edges,
            )
        except StopRun as stop:
            await session.rollback()
            note = (
                f"stopped cleanly ({stop.reason}); the edges stay pending — "
                "the periodic job continues"
            )
            results.append((before, None, note))
            continue
        after = await _paper_report(session, paper)
        await session.commit()
        results.append((before, after, None))
        print(
            f"paper {paper.id}: {stats.linked_by_id} linked by id, {stats.linked_s2} by S2, "
            f"{stats.linked_crossref} by Crossref, key match (PubMed {stats.linked_key_pubmed}, "
            f"Crossref {stats.linked_key_crossref}), {stats.merged_into_existing} merged, "
            f"{stats.no_match} no_match, {stats.web} web, {stats.not_searchable} not_searchable, "
            f"{budget.queries} queries"
        )
    # The batched citation-key match of everything the per-paper passes collected.
    if key_edges:
        key_stats = ReferenceSearchStats()
        key_budget = SearchBudget(
            max_queries=max(0, limit - budget.queries), deadline=None, now=now
        )
        try:
            await run_key_matches(
                session,
                key_edges=key_edges,
                clients=clients,
                cache=cache,
                publish=PgEventPublisher(session),
                budget=key_budget,
                now=now,
                stats=key_stats,
            )
            await session.commit()
            print(
                f"key match phase: PubMed {key_stats.linked_key_pubmed}, "
                f"Crossref {key_stats.linked_key_crossref}, {key_stats.merged_into_existing} "
                f"merged, {key_stats.no_match} no_match, {key_budget.queries} queries"
            )
        except StopRun as stop:
            await session.rollback()
            print(f"key match phase stopped cleanly ({stop.reason}); edges stay pending")
    return results


def format_report(
    results: list[tuple[PaperReport, PaperReport | None, str | None]], *, applied: bool
) -> str:
    """The human-readable report: per paper, linked / raw by status / pending-with-id / web by the
    current rules, plus the after state of an apply run."""
    lines = [
        f"resolve_references ({'APPLY' if applied else 'DRY RUN'}): {len(results)} library paper(s)"
    ]
    for before, after, note in results:
        raw = ", ".join(
            f"{count} {status}" for status, count in sorted(before.raw_by_status.items())
        )
        lines.append(
            f"  paper {before.paper_id} {before.title!r}: {before.linked} linked; "
            f"raw: {raw or 'none'}; {before.pending_with_identifier} pending with an "
            f"identifier; {before.pending_with_key} pending with a citation key; "
            f"{before.web_by_current_rules} web by the current rules"
        )
        if after is not None:
            raw_after = ", ".join(
                f"{count} {status}" for status, count in sorted(after.raw_by_status.items())
            )
            lines.append(f"    after: {after.linked} linked; raw: {raw_after or 'none'}")
        if note is not None:
            lines.append(f"    {note}")
    if not applied:
        lines.append("  (dry run: no network call was made)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    paper_uuid = UUID(args.paper) if args.paper else None
    try:
        if args.apply:
            cache_repo, rate_limiter, breaker = build_pg_repos(sessionmaker)
            built = build_sources(
                settings,
                cache=cache_repo,
                rate_limiter=rate_limiter,
                breaker=breaker,
                usage=PgSourceUsageRecorder(sessionmaker),
            )
            clients = {client.name: client for client in built.all_clients()}
            try:
                async with engine.connect() as conn:
                    session = AsyncSession(bind=conn, expire_on_commit=False)
                    try:
                        print("waiting for the reference-search lock (a job run may hold it)…")
                        await session.execute(
                            text("SELECT pg_advisory_lock(hashtext(:key))"),
                            {"key": REFERENCE_SEARCH_LOCK_KEY},
                        )
                        await session.commit()
                        try:
                            results = await apply_run(
                                session,
                                clients=clients,
                                cache=cache_repo,
                                paper_id=paper_uuid,
                                limit=args.limit,
                            )
                            await session.commit()
                        finally:
                            await session.rollback()
                            await session.execute(
                                text("SELECT pg_advisory_unlock(hashtext(:key))"),
                                {"key": REFERENCE_SEARCH_LOCK_KEY},
                            )
                            await session.commit()
                    finally:
                        await session.close()
            finally:
                await built.http_client.aclose()
            print(format_report(results, applied=True))
        else:
            async with sessionmaker() as session:
                reports = await dry_run_report(session, paper_id=paper_uuid)
            results = [(report, None, None) for report in reports]
            print(format_report(results, applied=False))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--dry-run", dest="apply", action="store_false", help="report only, no network"
    )
    mode.add_argument("--apply", dest="apply", action="store_true", help="run the job's code now")
    parser.add_argument("--paper", default=None, help="one library paper id (default: all)")
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"search budget of an --apply run in real source queries (default: {DEFAULT_LIMIT})",
    )
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
