"""Remove the LLM-created labels that no library paper uses. **No LLM call and no network**:
safe to run against the live database by hand:

    python -m paperz.devtools.prune_labels --dry-run [--db-url URL]
    python -m paperz.devtools.prune_labels --apply   [--db-url URL]

A live label (``merged_into IS NULL``) is pruned when **all** of these hold, for the label and for
every label merged into it:

- the LLM created it (``created_by = llm``): a label a person created is never pruned;
- no library paper carries it: no non-rejected ``paper_labels`` row on a paper with
  ``in_library``;
- no person touched it on any paper: no ``human`` ``paper_labels`` row, rejected or not. A
  rejected row is a person's removal, which keeps the LLM from adding the label back;
- it has no review page and no review page revision.

The labels merged into a pruned label go with it: deleting a merge target would otherwise
un-merge them (the ``merged_into`` foreign key is ``ON DELETE SET NULL``). The deletion cascades to
the labels' aliases and to their hidden ``paper_labels`` rows on references; ``llm_usage`` rows
keep their cost with ``label_id`` set to NULL.

The label rows are locked (``FOR UPDATE``) before the plan is computed, so a labelling that commits
meanwhile either finishes first (and is seen) or waits. The dry run executes the same deletes in a
transaction that is rolled back, so its report is exactly what ``--apply`` does.
"""

import argparse
import asyncio
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import Executable, delete, func, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.core.db import create_engine
from paperz.core.settings import Settings, get_settings
from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Paper
from paperz.models.reviews import ReviewPage, ReviewPageRevision

__all__ = ["KeptLabel", "PruneReport", "PrunedLabel", "format_report", "main", "run"]

KEPT_CREATED_BY_PERSON = "created by a person"
KEPT_HUMAN_ROWS = "a person added or removed it on a paper"
KEPT_REVIEW_PAGE = "has a review page"
KEPT_LIBRARY_USE = "a label merged into it is used by a library paper"


@dataclass(frozen=True)
class PrunedLabel:
    """One pruned label, with the labels merged into it and the hidden assignments removed."""

    name: str
    merged: int
    assignments: int


@dataclass(frozen=True)
class KeptLabel:
    """One label no library paper uses that is kept, and why."""

    name: str
    reasons: tuple[str, ...]


@dataclass
class PruneReport:
    """What a run did (actual database changes, also in a dry run)."""

    applied: bool
    live_labels: int = 0
    used_labels: int = 0
    pruned: list[PrunedLabel] = field(default_factory=list)
    kept: list[KeptLabel] = field(default_factory=list)


async def _label_ids(session: AsyncSession, stmt: Executable) -> set[UUID]:
    return set((await session.execute(stmt)).scalars().all())


async def run(session: AsyncSession, *, apply: bool) -> PruneReport:
    """Prune the unused LLM-created labels (see the module docstring) inside ``session``; the
    caller commits or rolls back. ``apply`` only labels the report: the deletes always run."""
    report = PruneReport(applied=apply)
    rows = (
        await session.execute(
            select(Label.id, Label.name, Label.merged_into, Label.created_by)
            .order_by(Label.id)
            .with_for_update()
        )
    ).all()
    used = await _label_ids(
        session,
        select(PaperLabel.label_id)
        .join(Paper, Paper.id == PaperLabel.paper_id)
        .where(Paper.in_library.is_(True), PaperLabel.rejected.is_(False))
        .distinct(),
    )
    touched = await _label_ids(
        session,
        select(PaperLabel.label_id).where(PaperLabel.source == PaperLabelSource.HUMAN).distinct(),
    )
    reviewed = await _label_ids(
        session, union(select(ReviewPage.label_id), select(ReviewPageRevision.label_id))
    )
    assignments: dict[UUID, int] = {
        label_id: int(count)
        for label_id, count in (
            await session.execute(
                select(PaperLabel.label_id, func.count()).group_by(PaperLabel.label_id)
            )
        ).all()
    }

    merged_into_target: dict[UUID, list[UUID]] = defaultdict(list)
    for row in rows:
        if row.merged_into is not None:
            merged_into_target[row.merged_into].append(row.id)

    def group_of(label_id: UUID) -> list[UUID]:
        """The label and every label whose ``merged_into`` chain ends at it."""
        group: list[UUID] = []
        pending = [label_id]
        while pending:
            current = pending.pop()
            group.append(current)
            pending.extend(merged_into_target.get(current, ()))
        return group

    by_id = {row.id: row for row in rows}
    live = [row for row in rows if row.merged_into is None]
    report.live_labels = len(live)
    to_delete: list[UUID] = []
    for row in sorted(live, key=lambda r: (r.name.lower(), r.id)):
        if row.id in used:
            report.used_labels += 1
            continue
        group = group_of(row.id)
        reasons: list[str] = []
        if any(by_id[member].created_by != LabelCreatedBy.LLM for member in group):
            reasons.append(KEPT_CREATED_BY_PERSON)
        if any(member in touched for member in group):
            reasons.append(KEPT_HUMAN_ROWS)
        if any(member in reviewed for member in group):
            reasons.append(KEPT_REVIEW_PAGE)
        if any(member in used for member in group):
            reasons.append(KEPT_LIBRARY_USE)
        if reasons:
            report.kept.append(KeptLabel(name=row.name, reasons=tuple(reasons)))
            continue
        report.pruned.append(
            PrunedLabel(
                name=row.name,
                merged=len(group) - 1,
                assignments=sum(assignments.get(member, 0) for member in group),
            )
        )
        to_delete.extend(group)

    if to_delete:
        await session.execute(
            delete(Label)
            .where(Label.id.in_(to_delete))
            .execution_options(synchronize_session=False)
        )
    return report


def format_report(report: PruneReport) -> str:
    """The human-readable output: counts, then one line per pruned and kept label."""
    merged = sum(label.merged for label in report.pruned)
    hidden = sum(label.assignments for label in report.pruned)
    lines = [
        f"prune_labels ({'APPLY' if report.applied else 'DRY RUN'}): "
        f"{report.live_labels} live label(s), {report.used_labels} used by library papers",
        f"  pruned: {len(report.pruned)} label(s) (+{merged} merged into them), "
        f"{hidden} hidden assignment(s) on references removed",
        f"  kept:   {len(report.kept)} unused label(s)",
    ]
    for label in report.pruned:
        extra = f", +{label.merged} merged" if label.merged else ""
        lines.append(f"  - pruned {label.name!r} ({label.assignments} on references{extra})")
    for kept in report.kept:
        lines.append(f"  - kept {kept.name!r}: {'; '.join(kept.reasons)}")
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
                report = await run(session, apply=args.apply)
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
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="report only")
    mode.add_argument("--apply", dest="apply", action="store_true", help="delete the labels")
    parser.add_argument("--db-url", default=None, help="database URL (default: settings)")
    args = parser.parse_args(argv)
    return asyncio.run(_amain(args))


if __name__ == "__main__":
    sys.exit(main())
