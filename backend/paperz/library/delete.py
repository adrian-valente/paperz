"""Deleting a library paper (follow-up round D2): the impact preview and the delete itself.

``GET /papers/{id}/deletion-impact`` (:func:`deletion_impact`) is what the confirm dialog
shows: one aggregate query per count, no N+1. ``DELETE /papers/{id}``
(:func:`delete_library_paper`) removes the paper in one transaction:

- the paper row is locked (``FOR UPDATE``) and re-checked: a ``running`` queue item answers 409
  (the worker holds that row; the user can drop the item or wait) — queued, parked and failed
  items go with the paper (``queue_items.paper_id`` is ``ON DELETE CASCADE``);
- **citers keep the reference as written**: every ``citations`` row with ``cited_id`` = the paper
  gets ``raw_title`` / ``raw_year`` / ``raw_authors`` / ``raw_venue`` / ``raw_url`` filled where
  still NULL, from the paper (``raw_url``: its DOI URL, else arXiv, else the landing URL) — one
  ``UPDATE`` with ``COALESCE``; the paper delete then sets ``cited_id`` to NULL (``ON DELETE
  SET NULL``) and the References list shows the title through the raw fields
  (:func:`paperz.references.display.display_title`);
- **orphan references go** (:func:`delete_orphan_references`): every reference the paper cited is
  deleted when it is not in the library, no other paper cites it anymore, it has no human data
  and no pending reference check points to it — the same guards
  :func:`paperz.references.apply.maybe_delete_stub` applies, minus its "never processed" rule (a
  reference the old exploration analysed is still an orphan once nothing cites it);
- everything else follows the existing foreign keys: cascade for the paper's artifacts, texts,
  sections, summaries, classifications, labels, annotations, notes, aliases and queue items,
  ``SET NULL`` for ``llm_usage``, ``step_timings``, ``labels.created_from_paper_id`` and
  ``papers.discovered_from``;
- stored blobs (PDF, TEI) are **not** deleted here: the rows pointing at them cascade away, so
  the daily blob GC (:mod:`paperz.core.blob_gc`) sees the keys as unreferenced in
  :func:`paperz.core.blob_gc.referenced_blob_keys` and collects them once they are past its
  minimum age.

After the commit the route publishes :class:`paperz.contracts.events.PaperDeleted` on
``paperz_events`` (delivered on commit, like every other event).
"""

from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, QueueItemState
from paperz.library import library_predicate
from paperz.library.query import effective_label_pairs_query
from paperz.models.annotations import Annotation
from paperz.models.labels import Label, PaperLabel
from paperz.models.papers import Artifact, Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.users import UserPaperState
from paperz.pipeline.references import display_authors
from paperz.queue.service import authors_by_paper
from paperz.references.apply import stub_has_human_data, stub_referenced_by_pending_check
from paperz.schemas.papers import PaperDeletionImpact, PaperLabelChip

__all__ = [
    "PaperDeleteError",
    "delete_library_paper",
    "delete_orphan_references",
    "deletion_impact",
    "reference_url_of",
]


class PaperDeleteError(Exception):
    """Why the delete was refused; the route turns it into the HTTP answer."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def reference_url_of(paper: Paper, landing_url: str | None) -> str | None:
    """The URL a citers' raw reference points at: the DOI URL, else the arXiv abstract page,
    else the paper's landing URL."""
    if paper.doi:
        return f"https://doi.org/{paper.doi}"
    if paper.arxiv_id:
        return f"https://arxiv.org/abs/{paper.arxiv_id}"
    return landing_url


async def _landing_url(session: AsyncSession, paper_id: UUID) -> str | None:
    """The paper's ``landing_url`` artifact URL (the first one), if it has one."""
    return (
        await session.execute(
            select(Artifact.url)
            .where(Artifact.paper_id == paper_id, Artifact.kind == ArtifactKind.LANDING_URL)
            .order_by(Artifact.created_at, Artifact.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def deletion_impact(
    session: AsyncSession, paper: Paper, user_id: UUID
) -> PaperDeletionImpact:
    """``GET /papers/{id}/deletion-impact``: the counts behind the confirm dialog, each in one
    query (no N+1). The caller must be signed in; the paper must be in the library (the route
    checks)."""
    paper_id = paper.id
    landing_url = await _landing_url(session, paper_id)
    annotation_row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Annotation.user_id != user_id),
            ).where(Annotation.paper_id == paper_id)
        )
    ).one()
    annotations, annotations_by_others = (int(value) for value in annotation_row)
    own_state = await session.get(UserPaperState, (user_id, paper_id))
    has_own_note = own_state is not None and bool(own_state.note_md and own_state.note_md.strip())
    other_notes = list(
        (
            await session.execute(
                select(UserPaperState.user_id).where(
                    UserPaperState.paper_id == paper_id,
                    UserPaperState.user_id != user_id,
                    UserPaperState.note_md.is_not(None),
                    func.length(UserPaperState.note_md) > 0,
                )
            )
        )
        .scalars()
        .all()
    )
    # The effective labels (human overrides, rejected excluded, merges resolved to their
    # target), resolved to their label rows in one query.
    pairs = effective_label_pairs_query(PaperLabel.paper_id == paper_id)
    label_rows = await session.execute(
        select(Label.id, Label.name, Label.pool_id)
        .join(pairs, pairs.c.label_id == Label.id)
        .distinct()
    )
    labels = [
        PaperLabelChip(label_id=label_id, name=name, pool_id=pool_id)
        for label_id, name, pool_id in label_rows.all()
    ]
    predicate = await library_predicate(session)
    citing = list(
        (
            await session.execute(
                select(Citation.citing_id)
                .where(
                    Citation.cited_id == paper_id,
                    Citation.citing_id.in_(select(Paper.id).where(predicate)),
                )
                .distinct()
            )
        )
        .scalars()
        .all()
    )
    processing = bool(
        (
            await session.execute(
                select(func.count())
                .select_from(QueueItem)
                .where(QueueItem.paper_id == paper_id, QueueItem.state == QueueItemState.RUNNING)
            )
        ).scalar_one()
    )
    return PaperDeletionImpact(
        title=paper.title,
        landing_url=landing_url,
        annotations=annotations,
        annotations_by_others=annotations_by_others,
        has_own_note=has_own_note,
        other_notes=other_notes,
        labels=labels,
        citing_library_papers=citing,
        processing=processing,
    )


async def delete_orphan_references(session: AsyncSession, cited_ids: list[UUID]) -> list[UUID]:
    """Delete the references that became orphans: for each cited paper of the deleted one,
    remove it when it is not in the library (and was never added by a user), no other paper
    cites it anymore, it carries no human data and no pending reference check points to it.
    Returns the deleted paper ids."""
    deleted: list[UUID] = []
    for stub_id in dict.fromkeys(cited_ids):  # de-duplicated, order kept
        stub = await session.get(Paper, stub_id)
        if stub is None or stub.in_library or stub.added_by is not None:
            continue
        other_edges = (
            await session.execute(
                select(func.count()).select_from(Citation).where(Citation.cited_id == stub_id)
            )
        ).scalar_one()
        if int(other_edges) > 0:
            continue
        if await stub_has_human_data(session, stub_id):
            continue
        if await stub_referenced_by_pending_check(session, stub_id):
            continue
        await session.execute(
            delete(Paper).where(Paper.id == stub_id).execution_options(synchronize_session=False)
        )
        session.expunge(stub)  # the row is gone; do not leave a ghost in the identity map
        deleted.append(stub_id)
    return deleted


async def delete_library_paper(session: AsyncSession, paper_id: UUID) -> None:
    """``DELETE /papers/{id}``: delete one library paper in the caller's transaction (the route
    commits). Locks the paper row, re-checks for a running item, fills the citers' raw fields,
    deletes the paper (the foreign keys cascade / set NULL) and removes the orphan references it
    cited. Raises :class:`PaperDeleteError` (404 unknown, 409 reference, 409 running item);
    never commits."""
    paper = (
        await session.execute(select(Paper).where(Paper.id == paper_id).with_for_update())
    ).scalar_one_or_none()
    if paper is None:
        raise PaperDeleteError(404, "paper not found")
    if not paper.in_library:
        raise PaperDeleteError(409, "not_in_library")
    running = (
        await session.execute(
            select(func.count())
            .select_from(QueueItem)
            .where(QueueItem.paper_id == paper_id, QueueItem.state == QueueItemState.RUNNING)
        )
    ).scalar_one()
    if int(running) > 0:
        raise PaperDeleteError(
            409,
            "paper is being processed right now; drop the queue item or wait for it to finish",
        )

    # Citers keep the reference as written: fill the raw fields where they are NULL, from the
    # paper, in one UPDATE. The delete below then sets cited_id to NULL (ON DELETE SET NULL).
    authors = await authors_by_paper(session, [paper_id])
    raw_authors = display_authors([author.name for author in authors.get(paper_id, [])])
    raw_url = reference_url_of(paper, await _landing_url(session, paper_id))
    await session.execute(
        update(Citation)
        .where(Citation.cited_id == paper_id)
        .execution_options(synchronize_session=False)
        .values(
            raw_title=func.coalesce(Citation.raw_title, paper.title),
            raw_year=func.coalesce(Citation.raw_year, paper.year),
            raw_authors=func.coalesce(Citation.raw_authors, raw_authors),
            raw_venue=func.coalesce(Citation.raw_venue, paper.venue),
            raw_url=func.coalesce(Citation.raw_url, raw_url),
        )
    )
    # The references the paper cited, before their edges cascade away.
    cited_ids = [
        cited_id
        for cited_id in (
            await session.execute(
                select(Citation.cited_id).where(
                    Citation.citing_id == paper_id, Citation.cited_id.is_not(None)
                )
            )
        )
        .scalars()
        .all()
        if cited_id is not None
    ]
    await session.execute(
        delete(Paper).where(Paper.id == paper_id).execution_options(synchronize_session=False)
    )
    session.expunge(paper)  # the row is gone; do not leave a ghost in the identity map
    await delete_orphan_references(session, cited_ids)
