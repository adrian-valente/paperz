"""Re-apply already decided reference checks under the current rules (R9). **No LLM call and no
network**: safe to run against the live database by hand:

    python -m paperz.devtools.reapply_reference_checks --dry-run [--paper <uuid>] [--db-url URL]
    python -m paperz.devtools.reapply_reference_checks --apply   [--paper <uuid>] [--db-url URL]

For every decided ``different_work`` on a ``pair_mismatch`` / ``artifact_check`` whose edge
still exists (the latest decision of each item), the tool runs
:func:`paperz.references.apply.reapply_split_verdict`:

- a junk Semantic Scholar candidate (the model's ``implausible_candidate`` basis, confirmed by a
  generic title and no arXiv id: "Anomaly", "Google", "Cursor") loses its link: its edge is
  folded into the written reference's edge, and its stub goes through the usual deletion rule
  (never processed, not a seed, not user-added, no other citing edge, no human data);
- a raw edge duplicated by an earlier split is merged into the check's own raw edge.

The decision rows (verdict, basis, reason) are not changed. The dry run executes the same code
inside a transaction that is rolled back, so its counts are the actual changes; a second
``--apply`` changes nothing.
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.references import ReferenceCheckKind, ReferenceCheckVerdict
from paperz.core.db import create_engine
from paperz.core.settings import Settings, get_settings
from paperz.models.references import ReferenceCheck
from paperz.references.apply import reapply_split_verdict

__all__ = ["ReapplyReport", "format_report", "main", "run"]


@dataclass
class ReapplyReport:
    """What a run changed (actual database changes, also in a dry run)."""

    applied: bool
    checks_scanned: int = 0
    links_removed: int = 0
    stubs_deleted: int = 0
    stubs_kept: int = 0
    duplicates_merged: int = 0
    changes: list[str] = field(default_factory=list)


def _label(payload: dict[str, object] | None) -> str:
    payload = payload or {}
    return str(payload.get("title") or payload.get("raw") or "?")[:80]


async def run(session: AsyncSession, *, apply: bool, paper_id: UUID | None = None) -> ReapplyReport:
    """Re-apply every applicable decision (see the module docstring) inside ``session``; the
    caller commits or rolls back."""
    report = ReapplyReport(applied=apply)
    query = (
        select(ReferenceCheck)
        .where(
            ReferenceCheck.state == "decided",
            ReferenceCheck.verdict == ReferenceCheckVerdict.DIFFERENT_WORK.value,
            ReferenceCheck.kind.in_(
                (ReferenceCheckKind.PAIR_MISMATCH.value, ReferenceCheckKind.ARTIFACT_CHECK.value)
            ),
        )
        .order_by(ReferenceCheck.citing_id, ReferenceCheck.item_key, ReferenceCheck.created_at)
    )
    if paper_id is not None:
        query = query.where(ReferenceCheck.citing_id == paper_id)
    rows = (await session.execute(query)).scalars().all()
    # only the latest decision of each item (an older one may describe a superseded parse)
    latest: dict[tuple[UUID, str], ReferenceCheck] = {}
    for row in rows:
        latest[(row.citing_id, row.item_key)] = row
    for check in latest.values():
        report.checks_scanned += 1
        result = await reapply_split_verdict(session, check)
        if result is None:
            continue
        where = f"paper {check.citing_id} {check.item_key}"
        if result.unlinked:
            report.links_removed += 1
            report.changes.append(
                f"[unlink] {where}: S2 {_label(check.candidate_json)!r} "
                f"-> written {_label(check.reference_json)!r}"
            )
        if result.stub_deleted is not None:
            report.stubs_deleted += 1
        if result.stub_kept is not None:
            report.stubs_kept += 1
        if result.merged_raw_edge is not None:
            report.duplicates_merged += 1
            report.changes.append(f"[merge duplicate] {where}: {_label(check.reference_json)!r}")
    return report


def format_report(report: ReapplyReport) -> str:
    """The human-readable output: counts, then one line per change."""
    lines = [
        f"reapply_reference_checks ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.checks_scanned} decided split check(s) scanned",
        f"  junk S2 links removed:           {report.links_removed}",
        f"  stubs deleted / kept:            {report.stubs_deleted} / {report.stubs_kept}",
        f"  duplicate written edges merged:  {report.duplicates_merged}",
    ]
    lines.extend(f"  {change}" for change in report.changes)
    if not report.applied:
        lines.append("  (dry run: executed in a rolled-back transaction; nothing was written)")
    return "\n".join(lines)


async def _amain(args: argparse.Namespace) -> int:
    settings = Settings(database_url=args.db_url) if args.db_url else get_settings()
    engine = create_engine(settings)
    try:
        async with engine.connect() as conn:
            tr = await conn.begin()
            session = AsyncSession(bind=conn, join_transaction_mode="create_savepoint")
            try:
                report = await run(
                    session,
                    apply=args.apply,
                    paper_id=UUID(args.paper) if args.paper else None,
                )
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
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="report only")
    mode.add_argument("--apply", dest="apply", action="store_true", help="write the changes")
    parser.add_argument("--paper", default=None, help="restrict to this citing paper (uuid)")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
