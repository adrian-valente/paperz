"""Applying one pool's labelling result to ``paper_labels`` / ``paper_pool_labelings`` (design
§4.5, §6.5c, §3 "human overrides win").

Per (paper, pool) run of the ``label`` sub-step:

- the paper's **LLM rows of that pool are replaced**: rows for labels no longer returned are
  deleted, the returned ones are written with confidence / rationale / model / prompt version
  (basis included). **Human rows are never touched** — a human-added label survives a relabel
  untouched, and a label with a human ``rejected`` row (a human removal) is never written as an
  LLM row again.
- at most ``label_pools.max_labels_per_paper`` LLM labels are written, highest confidence first
  (proposed-new-label assignments carry no confidence and sort last).
- ``paper_pool_labelings`` is upserted (model, composite ``prompt_version`` incl. the basis,
  the pool's ``version``, ``stale = false``) — the record that makes the labelling "current"
  even when it produced no label.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import PaperLabelSource
from paperz.models.labels import Label, LabelPool, PaperLabel, PaperPoolLabeling

__all__ = ["LabelAssignment", "apply_pool_labelling", "human_rejected_label_ids"]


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


async def apply_pool_labelling(
    session: AsyncSession,
    *,
    paper_id: UUID,
    pool: LabelPool,
    assignments: list[LabelAssignment],
    model: str,
    prompt_version: str,
) -> PaperPoolLabeling:
    """Replace the paper's LLM ``paper_labels`` rows of ``pool`` with ``assignments`` (capped,
    human-rejected labels excluded) and upsert the ``paper_pool_labelings`` row. Human rows are
    never touched. No explicit flush (see the comment at the end); the caller's transaction owns
    the commit."""
    rejected = await human_rejected_label_ids(session, paper_id)
    # Delete the pool's current LLM rows of this paper (labels no longer returned disappear).
    await session.execute(
        delete(PaperLabel).where(
            PaperLabel.paper_id == paper_id,
            PaperLabel.source == PaperLabelSource.LLM,
            PaperLabel.label_id.in_(select(Label.id).where(Label.pool_id == pool.id)),
        )
    )
    # One row per label (the LLM may return the same label via a name and an alias): keep the
    # highest confidence (``None`` — a proposed new label — sorts below any real confidence).
    best: dict[UUID, LabelAssignment] = {}
    for assignment in assignments:
        if assignment.label.pool_id != pool.id:
            continue
        if assignment.label.id in rejected:
            continue  # a human removed this label from the paper: never re-added by the LLM
        current = best.get(assignment.label.id)
        if current is None or _confidence_of(assignment) > _confidence_of(current):
            best[assignment.label.id] = assignment
    # Cap at max_labels_per_paper, highest confidence first (None confidence sorts last).
    cap = max(1, pool.max_labels_per_paper)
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
        await session.execute(
            select(PaperPoolLabeling).where(
                PaperPoolLabeling.paper_id == paper_id, PaperPoolLabeling.pool_id == pool.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        # A labelling staged but not yet flushed in this transaction (the analyze loop runs under
        # no_autoflush) is the row to update, not a new one.
        for obj in session.new:
            if (
                isinstance(obj, PaperPoolLabeling)
                and obj.paper_id == paper_id
                and obj.pool_id == pool.id
            ):
                row = obj
                break
    if row is None:
        row = PaperPoolLabeling(paper_id=paper_id, pool_id=pool.id)
        session.add(row)
    row.model = model
    row.prompt_version = prompt_version
    row.pool_version = pool.version
    row.stale = False
    row.labelled_at = datetime.now(UTC)
    # No explicit flush: within the analyze step / the pdf_search hook the writes stay pending
    # until the step's final flush (or the runner's commit), so no INSERT's FK check locks the
    # ``papers`` row across a later LLM call. Normal (autoflush) sessions flush at the next read.
    return row
