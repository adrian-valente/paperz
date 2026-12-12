"""Backfill reference metadata (L1, sprint 6): fetch metadata + abstract for every reference that
never had it, reusing the ``references`` step's fetch. **Network**: it calls Semantic Scholar
(batch), PubMed and Crossref through the app's normal source clients (cache, rate limit, retry,
circuit breaker all apply):

    python -m paperz.devtools.backfill_reference_metadata --dry-run [--limit N] [--db-url URL]
    python -m paperz.devtools.backfill_reference_metadata --apply   [--limit N] [--db-url URL]

For every paper that is **not in the library** and has ``metadata_fetched_at IS NULL`` (a
reference the ``references`` step never attempted), in batches of
:data:`BATCH_SIZE`, the tool runs
:func:`~paperz.pipeline.steps.reference_metadata.fetch_papers_metadata` (S2 batch per
identifier, then the PubMed batch and the capped Crossref fallbacks for abstracts),
committing per batch. Existing values and human edits are never overwritten (the upsert fills
only empty fields); dedup merges are handled by the same merge path. The dry run executes the
same code inside transactions that are rolled back, so its counts are the actual changes.
"""

import argparse
import asyncio
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import SourceClient
from paperz.core.db import create_engine
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.core.source_usage import PgSourceUsageRecorder
from paperz.models.papers import Paper
from paperz.pipeline.steps.reference_metadata import (
    CROSSREF_MAX_PER_PAPER,
    ReferenceMetadataStats,
    fetch_papers_metadata,
)
from paperz.sources import build_sources

__all__ = ["BATCH_SIZE", "BackfillReport", "format_report", "main", "run"]

#: How many references one batch fetches (committed per batch).
BATCH_SIZE = 500


@dataclass
class BackfillReport:
    """What a run did (actual database changes, also in a dry run)."""

    applied: bool
    candidates: int = 0
    batches: int = 0
    stats: ReferenceMetadataStats = field(default_factory=ReferenceMetadataStats)


def _accumulate(total: ReferenceMetadataStats, batch: ReferenceMetadataStats) -> None:
    total.candidates += batch.candidates
    total.fetched += batch.fetched
    total.abstracts_filled += batch.abstracts_filled
    total.field_updates += batch.field_updates
    total.merged += batch.merged
    total.failed += batch.failed


async def _candidates(
    session: AsyncSession, *, after: UUID | None, limit: int | None
) -> list[Paper]:
    """The next batch of references that never had their metadata fetched, by id (deterministic)."""
    stmt = select(Paper).where(Paper.in_library.is_(False), Paper.metadata_fetched_at.is_(None))
    if after is not None:
        stmt = stmt.where(Paper.id > after)
    stmt = stmt.order_by(Paper.id)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await session.execute(stmt)).scalars().all())


async def run(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    apply: bool,
    limit: int | None = None,
    clients: Mapping[SourceName, SourceClient] | None = None,
) -> BackfillReport:
    """Fetch the missing reference metadata in batches, committing per batch when ``apply``.

    ``clients`` overrides the source clients (tests inject the in-memory harness clients; the
    production default builds them from the settings over Postgres repos). Returns the report;
    the caller closes the engine.
    """
    report = BackfillReport(applied=apply)
    owned_http: httpx.AsyncClient | None = None
    async with sessionmaker() as session:
        if clients is None:
            cache_repo, rate_limiter, breaker = build_pg_repos(sessionmaker)
            built = build_sources(
                get_settings(),
                cache=cache_repo,
                rate_limiter=rate_limiter,
                breaker=breaker,
                usage=PgSourceUsageRecorder(sessionmaker),
            )
            clients = {client.name: client for client in built.all_clients()}
            owned_http = built.http_client
        try:
            after: UUID | None = None
            while True:
                want = (
                    BATCH_SIZE
                    if limit is None
                    else min(BATCH_SIZE, limit - report.stats.candidates)
                )
                if want <= 0:
                    break
                batch_papers = await _candidates(session, after=after, limit=want)
                if not batch_papers:
                    break
                report.batches += 1
                batch_stats = await fetch_papers_metadata(
                    session,
                    batch_papers,
                    clients=clients,
                    crossref_cap=max(CROSSREF_MAX_PER_PAPER, len(batch_papers)),
                )
                _accumulate(report.stats, batch_stats)
                after = batch_papers[-1].id
                if apply:
                    await session.commit()
                else:
                    await session.rollback()
        finally:
            if owned_http is not None:
                await owned_http.aclose()
    return report


def format_report(report: BackfillReport) -> str:
    """The human-readable output: counts, per batch."""
    stats = report.stats
    lines = [
        f"backfill_reference_metadata ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.batches} batch(es), {stats.candidates} reference(s) attempted",
        f"  fetched (a source answered):  {stats.fetched}",
        f"  abstracts filled:              {stats.abstracts_filled}",
        f"  fields updated:                {stats.field_updates}",
        f"  merged by dedup:               {stats.merged}",
        f"  no source answered:            {stats.failed}",
    ]
    if not report.applied:
        lines.append("  (dry run: executed in rolled-back transactions; nothing was written)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    try:
        sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
        report = await run(sessionmaker, apply=args.apply, limit=args.limit)
        print(format_report(report))
        return 0
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="report only")
    mode.add_argument("--apply", dest="apply", action="store_true", help="write the changes")
    parser.add_argument("--limit", type=int, default=None, help="stop after N references")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
