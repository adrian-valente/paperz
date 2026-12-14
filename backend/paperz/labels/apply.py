"""Applying the one labelling result of a paper to ``paper_labels`` / ``paper_labelings`` (design
§4.5, §6.5c, §3 "human overrides win"; follow-up round 2026-12-14: one call per paper, no pools).

One run of the ``label`` sub-step:

- the paper's **LLM rows are replaced** (all of them, the whole vocabulary): rows for labels no
  longer returned are deleted, the returned ones are written with confidence / rationale / model /
  prompt version (basis included). **Human rows are never touched** — a human-added label survives
  a relabel untouched, and a label with a human ``rejected`` row (a human removal) is never written
  as an LLM row again.
- at most ``max_labels_per_paper`` (the ``labels.labelling`` setting) LLM labels are written,
  highest confidence first (proposed-new-label assignments carry no confidence and sort last).
- ``paper_labelings`` is upserted (model, composite ``prompt_version`` incl. the basis, the
  ``labels.labelling`` version, ``stale = false``) — the record that makes the labelling "current"
  even when it produced no label.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import PaperLabelSource
from paperz.models.labels import Label, PaperLabel, PaperLabeling

__all__ = ["LabelAssignment", "apply_paper_labelling", "human_rejected_label_ids"]


@dataclass(frozen=True)
class LabelAssignment:
    """One resolved assignment of the LLM's answer: the label, its confidence (``None`` for a
    proposed new label) and the rationale."""

    label: Label
    confidence: float | None
    rationale: str | None


def _confidence_of(assignment: LabelAssignment) -> float:
    """The sort/dedup key of a confidence: ``None`` (a proposed new label) sorts below 0.0."""
    return assignment.confidence if assignment.confidence is not None else -1.0


async def human_rejected_label_ids(session: AsyncSession, paper_id: UUID) -> set[UUID]:
    """The labels a human removed from this paper (``source = human, rejected = true`` rows).
    The LLM never re-adds them (design §3)."""
    rows = (
        await session.execute(
            select(PaperLabel.label_id).where(
                PaperLabel.paper_id == paper_id,
                PaperLabel.source == PaperLabelSource.HUMAN,
                PaperLabel.rejected.is_(True),
            )
        )
    ).scalars()
    return set(rows.all())


async def apply_paper_labelling(
    session: AsyncSession,
    *,
    paper_id: UUID,
    assignments: list[LabelAssignment],
    max_labels: int,
    model: str,
    prompt_version: str,
    labelling_version: int,
) -> PaperLabeling:
    """Replace the paper's LLM ``paper_labels`` rows with ``assignments`` (capped at
    ``max_labels``, human-rejected labels excluded) and upsert the ``paper_labelings`` row. Human
    rows are never touched. No explicit flush (see the comment at the end); the caller's
    transaction owns the commit."""
    rejected = await human_rejected_label_ids(session, paper_id)
    # Delete the paper's current LLM rows (labels no longer returned disappear).
    await session.execute(
        delete(PaperLabel).where(
            PaperLabel.paper_id == paper_id,
            PaperLabel.source == PaperLabelSource.LLM,
        )
    )
    # One row per label (the LLM may return the same label via a name and an alias): keep the
    # highest confidence (``None`` — a proposed new label — sorts below any real confidence).
    best: dict[UUID, LabelAssignment] = {}
    for assignment in assignments:
        if assignment.label.id in rejected:
            continue  # a human removed this label from the paper: never re-added by the LLM
        current = best.get(assignment.label.id)
        if current is None or _confidence_of(assignment) > _confidence_of(current):
            best[assignment.label.id] = assignment
    # Cap at max_labels, highest confidence first (None confidence sorts last).
    cap = max(1, max_labels)
    ordered = sorted(
        best.values(),
        key=lambda a: (-_confidence_of(a), str(a.label.id)),
    )[:cap]
    for assignment in ordered:
        session.add(
            PaperLabel(
                paper_id=paper_id,
                label_id=assignment.label.id,
                source=PaperLabelSource.LLM,
                rejected=False,
                confidence=assignment.confidence,
                rationale=assignment.rationale,
                model=model,
                prompt_version=prompt_version,
            )
        )
    row = (
        await session.execute(select(PaperLabeling).where(PaperLabeling.paper_id == paper_id))
    ).scalar_one_or_none()
    if row is None:
        # A labelling staged but not yet flushed in this transaction (the analyze loop runs under
        # no_autoflush) is the row to update, not a new one.
        for obj in session.new:
            if isinstance(obj, PaperLabeling) and obj.paper_id == paper_id:
                row = obj
                break
    if row is None:
        row = PaperLabeling(paper_id=paper_id)
        session.add(row)
    row.model = model
    row.prompt_version = prompt_version
    row.labelling_version = labelling_version
    row.stale = False
    row.labelled_at = datetime.now(UTC)
    # No explicit flush: within the analyze step / the pdf_search hook the writes stay pending
    # until the step's final flush (or the runner's commit), so no INSERT's FK check locks the
    # ``papers`` row across a later LLM call. Normal (autoflush) sessions flush at the next read.
    return row
