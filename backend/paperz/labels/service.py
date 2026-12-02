"""Labels service: pools, labels, merges, paper labels, library filters and the labelling
backfill (design §4.5, §6.5c, §9.5, §11; planning/2026-11-30-sprint-3.md T33).

All functions run in the caller's transaction and never commit — the API routes commit (so the
``paperz_events`` NOTIFY payloads of published events are delivered on commit). Read functions
batch their queries (no per-row N+1). Errors are raised as :class:`LabelsError`, which the API
layer translates into the documented 404/409/422 answers.

Semantics implemented here (binding; see the models' docstrings too):

- **Effective label** of a paper: a ``paper_labels`` row with ``rejected = false`` and no rejected
  sibling row for the same (paper, label). A human removal writes ``source = human,
  rejected = true`` next to the kept LLM row, so the UI can show "LLM suggested, you removed" and
  the LLM never re-adds the label.
- **Pool edits**: changing ``description``/``guidance`` bumps the pool ``version`` and marks its
  ``paper_pool_labelings`` stale; changing ``name``/``max_labels_per_paper``/``auto_label`` does
  not. Archived pools stop receiving labellings; their labels stay readable.
- **Manual pools (R3, ``auto_label = false``, e.g. the seeded "My labels")**: the LLM never labels
  them — only humans put their labels on papers. The ``label`` sub-step and the ``pdf_search``
  abstract hook skip them (no ``label_paper`` call, no ``paper_pool_labelings`` row), their
  labelling is always current (the currency rule ignores them), their labels are never candidates
  in any prompt, and "Label existing papers" refuses them with 409. Human add/remove/create/
  rename/merge work as for any pool. Switching auto → manual stops future labelling but keeps the
  existing rows; switching back resumes labelling through the usual currency rule.
- **Name collisions** are case-insensitive within a pool, against non-merged label names *and*
  aliases.
- **Merge X into Y** (same pool, neither merged): repoints X's ``paper_labels`` to Y per
  (paper, source) — on a conflict Y's row is kept, but the higher confidence wins for LLM rows
  and a human non-rejected row wins over a rejected one; moves X's aliases to Y and adds X's name
  as an alias of Y; repoints labels previously merged into X; sets ``X.merged_into = Y``; review
  pages (R2 opt-in — a merge never creates a page out of nothing): when X had a page and Y has
  none, Y inherits X's content as its page via a ``merge`` revision and is flagged for a full
  rebuild on its next manual update; when Y already has a page, X's page is appended to Y's
  revision history (``trigger = merge``) and Y is flagged. X's revisions are never deleted. All
  in one transaction.
- **Labelling backfill**: eligible papers are parsed papers (they carry a PDF) plus parked
  ``needs_pdf`` papers with a usable abstract (the U2 ``ABSTRACT_MIN_CHARS`` threshold), whose
  labelling for the pool is not current (missing, stale, or an older pool/prompt version). Papers
  with a queued/running item are skipped; parked items are reused by the enqueuer.
"""

from collections import defaultdict
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from paperz.admin.outputs import attach_primary_types
from paperz.admin.reprocess import enqueue_reprocess
from paperz.admin.staleness import parse_prompt_version
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemState,
)
from paperz.contracts.events import LabelCreated, ReviewPageUpdated
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewAuthor,
    ReviewTrigger,
)
from paperz.contracts.pipeline import EventPublisher, StepName
from paperz.models.analysis import PaperClassification, PaperType
from paperz.models.labels import Label, LabelAlias, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.queue.service import authors_by_paper, citing_counts, list_item
from paperz.schemas.analysis import ClassificationBasis
from paperz.schemas.labels import (
    LabelCreate,
    LabelDetail,
    LabelListResponse,
    LabelOut,
    LabelPapersResponse,
    LabelPoolCreate,
    LabelPoolOut,
    LabelPoolUpdate,
    LabelUpdate,
    PaperLabelAddRequest,
)
from paperz.schemas.papers import (
    LabeledPaperOut,
    PaperLabelChip,
    PaperLabelOut,
    PaperLabelPoolOut,
    PaperListItem,
)

__all__ = [
    "LabelsError",
    "add_paper_label",
    "archive_pool",
    "attach_label_chips",
    "backfill_pool_papers",
    "create_label",
    "create_pool",
    "enqueue_label_backfill",
    "estimate_label_backfill",
    "get_label",
    "get_pool",
    "label_pool_papers",
    "list_pool_labels",
    "list_pools",
    "list_recent_labels",
    "merge_label",
    "paper_label_pools_out",
    "papers_label_filter",
    "papers_pool_filter",
    "papers_type_filter",
    "remove_paper_label",
    "update_label",
    "update_pool",
]

#: How many of the most recent ``llm_usage`` rows feed the backfill's average cost per call.
RECENT_USAGE_ROWS = 100


# --------------------------------------------------------------------------- errors
# ---------------------------------------------------------------------------


class LabelsError(Exception):
    """A domain error the API layer translates into its documented HTTP answer."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _not_found(detail: str) -> LabelsError:
    return LabelsError(404, detail)


def _conflict(detail: str) -> LabelsError:
    return LabelsError(409, detail)


def _unprocessable(detail: str) -> LabelsError:
    return LabelsError(422, detail)


# --------------------------------------------------------------------------- shared predicates
# ---------------------------------------------------------------------------


def _no_rejected_sibling() -> ColumnElement[bool]:
    """True when no ``paper_labels`` row for the same (paper, label) carries ``rejected = true``
    (only human removals set it), i.e. the outer row is *effective* (design §3)."""
    rejected = aliased(PaperLabel)
    return (
        ~select(1)
        .where(
            rejected.paper_id == PaperLabel.paper_id,
            rejected.label_id == PaperLabel.label_id,
            rejected.rejected.is_(True),
        )
        .exists()
    )


def _effective_rows() -> ColumnElement[bool]:
    """The ``paper_labels`` predicate for an effective (non-rejected) row."""
    return and_(PaperLabel.rejected.is_(False), _no_rejected_sibling())


def _merged_label_ids(label_id: UUID) -> ColumnElement[bool]:
    """``label_id`` plus every label merged into it (transitively) — the labels whose papers
    count for ``label_id`` (a merge repoints rows and ``merged_into`` pointers, so the chain is
    normally one hop; the recursion keeps the filter correct for any chain)."""
    merged = (
        select(Label.id.label("label_id"))
        .where(Label.id == label_id)
        .cte(name="merged_labels", recursive=True)
    )
    merged = merged.union(select(Label.id).where(Label.merged_into == merged.c.label_id))
    return PaperLabel.label_id.in_(select(merged.c.label_id))


def papers_label_filter(label_id: UUID) -> ColumnElement[bool]:
    """``GET /papers?label_id=…``: papers carrying the label effectively (non-rejected), including
    papers labelled with labels merged into it."""
    return (
        select(1)
        .where(PaperLabel.paper_id == Paper.id, _merged_label_ids(label_id), _effective_rows())
        .exists()
    )


def papers_pool_filter(pool_id: UUID) -> ColumnElement[bool]:
    """``GET /papers?pool_id=…``: papers carrying an effective label of the pool."""
    return (
        select(1)
        .select_from(PaperLabel)
        .join(Label, Label.id == PaperLabel.label_id)
        .where(PaperLabel.paper_id == Paper.id, Label.pool_id == pool_id, _effective_rows())
        .exists()
    )


def papers_type_filter(key: str) -> ColumnElement[bool]:
    """``GET /papers?type=…``: papers whose *effective* primary type has this key (the human
    override wins over the LLM row)."""
    human_row = (
        select(1)
        .where(
            PaperClassification.paper_id == Paper.id,
            PaperClassification.source == ClassificationSource.HUMAN,
        )
        .exists()
    )

    def type_matches(source: ClassificationSource) -> ColumnElement[bool]:
        return (
            select(1)
            .select_from(PaperClassification)
            .join(PaperType, PaperType.id == PaperClassification.primary_type_id)
            .where(
                PaperClassification.paper_id == Paper.id,
                PaperClassification.source == source,
                PaperType.key == key,
            )
            .exists()
        )

    return or_(
        type_matches(ClassificationSource.HUMAN),
        and_(~human_row, type_matches(ClassificationSource.LLM)),
    )


# --------------------------------------------------------------------------- lookups
# ---------------------------------------------------------------------------


async def get_pool(session: AsyncSession, pool_id: UUID) -> LabelPool:
    pool = await session.get(LabelPool, pool_id)
    if pool is None:
        raise _not_found("label pool not found")
    return pool


async def _get_label(session: AsyncSession, label_id: UUID) -> Label:
    label = await session.get(Label, label_id)
    if label is None:
        raise _not_found("label not found")
    return label


async def _get_paper(session: AsyncSession, paper_id: UUID) -> Paper:
    paper = await session.get(Paper, paper_id)
    if paper is None:
        raise _not_found("paper not found")
    return paper


async def _resolve_merged(session: AsyncSession, label: Label) -> Label:
    """Follow the ``merged_into`` chain to the final (non-merged) label, so paper-label routes
    accept a merged label id and act on its target."""
    seen: set[UUID] = set()
    current = label
    while current.merged_into is not None and current.id not in seen:
        seen.add(current.id)
        target = await session.get(Label, current.merged_into)
        if target is None:
            break
        current = target
    return current


async def _pool_name_taken(
    session: AsyncSession, name: str, *, exclude_pool_id: UUID | None = None
) -> bool:
    """Case-insensitive collision against the *active* pools (an archived pool frees its name,
    like the partial unique index)."""
    stmt = select(LabelPool.id).where(
        func.lower(LabelPool.name) == name.lower(), LabelPool.archived_at.is_(None)
    )
    if exclude_pool_id is not None:
        stmt = stmt.where(LabelPool.id != exclude_pool_id)
    return (await session.execute(stmt.limit(1))).first() is not None


async def _label_name_taken(
    session: AsyncSession, pool_id: UUID, name: str, *, exclude_label_id: UUID | None = None
) -> bool:
    """Case-insensitive collision within the pool, against non-merged label names *and* aliases
    (aliases are unique per pool on ``lower(alias)``)."""
    stmt = select(Label.id).where(
        Label.pool_id == pool_id,
        Label.merged_into.is_(None),
        func.lower(Label.name) == name.lower(),
    )
    alias_stmt = select(LabelAlias.id).where(
        LabelAlias.pool_id == pool_id, func.lower(LabelAlias.alias) == name.lower()
    )
    if exclude_label_id is not None:
        stmt = stmt.where(Label.id != exclude_label_id)
        alias_stmt = alias_stmt.where(LabelAlias.label_id != exclude_label_id)
    if (await session.execute(stmt.limit(1))).first() is not None:
        return True
    return (await session.execute(alias_stmt.limit(1))).first() is not None


# --------------------------------------------------------------------------- projections
# ---------------------------------------------------------------------------


async def _label_counts(session: AsyncSession, label_ids: list[UUID]) -> dict[UUID, int]:
    """``{label_id: papers currently carrying it}`` — effective (non-rejected) rows, one query."""
    if not label_ids:
        return {}
    rows = (
        await session.execute(
            select(PaperLabel.label_id, func.count(func.distinct(PaperLabel.paper_id)))
            .where(PaperLabel.label_id.in_(label_ids), _effective_rows())
            .group_by(PaperLabel.label_id)
        )
    ).all()
    return {row.label_id: int(row[1]) for row in rows}


async def _labels_out(session: AsyncSession, labels: list[Label]) -> list[LabelOut]:
    """Render ``labels`` as :class:`LabelOut` (aliases + effective paper counts batched)."""
    if not labels:
        return []
    ids = [label.id for label in labels]
    alias_rows = (
        (
            await session.execute(
                select(LabelAlias)
                .where(LabelAlias.label_id.in_(ids))
                .order_by(func.lower(LabelAlias.alias), LabelAlias.id)
            )
        )
        .scalars()
        .all()
    )
    aliases: dict[UUID, list[str]] = defaultdict(list)
    for row in alias_rows:
        aliases[row.label_id].append(row.alias)
    counts = await _label_counts(session, ids)
    return [
        LabelOut(
            id=label.id,
            pool_id=label.pool_id,
            name=label.name,
            description=label.description,
            created_by=label.created_by,
            created_from_paper_id=label.created_from_paper_id,
            merged_into=label.merged_into,
            aliases=aliases.get(label.id, []),
            paper_count=counts.get(label.id, 0),
            created_at=label.created_at,
            updated_at=label.updated_at,
        )
        for label in labels
    ]


async def _label_out(session: AsyncSession, label: Label) -> LabelOut:
    return (await _labels_out(session, [label]))[0]


async def _pools_out(session: AsyncSession, pools: list[LabelPool]) -> list[LabelPoolOut]:
    """Render ``pools`` as :class:`LabelPoolOut` (non-merged label counts batched)."""
    if not pools:
        return []
    rows = (
        await session.execute(
            select(Label.pool_id, func.count())
            .where(Label.pool_id.in_([p.id for p in pools]), Label.merged_into.is_(None))
            .group_by(Label.pool_id)
        )
    ).all()
    counts = {row.pool_id: int(row[1]) for row in rows}
    return [
        LabelPoolOut(
            id=pool.id,
            name=pool.name,
            description=pool.description,
            guidance=pool.guidance,
            auto_label=pool.auto_label,
            max_labels_per_paper=pool.max_labels_per_paper,
            version=pool.version,
            archived_at=pool.archived_at,
            label_count=counts.get(pool.id, 0),
            created_at=pool.created_at,
            updated_at=pool.updated_at,
        )
        for pool in pools
    ]


def _basis_of_prompt_version(prompt_version: str | None) -> ClassificationBasis | None:
    """Lazy import: the analyze package pulls in litellm, which the API process does not import
    at startup (the same pattern as :func:`paperz.api.papers._classification_basis`)."""
    from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version

    return basis_of_prompt_version(prompt_version)


# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


async def list_pools(session: AsyncSession, *, include_archived: bool) -> list[LabelPoolOut]:
    """All pools, active first then archived (when included), ordered by name."""
    stmt = select(LabelPool)
    if not include_archived:
        stmt = stmt.where(LabelPool.archived_at.is_(None))
    pools = list((await session.execute(stmt)).scalars().all())
    pools.sort(key=lambda p: (p.archived_at is not None, p.name.lower(), p.id))
    return await _pools_out(session, pools)


async def create_pool(session: AsyncSession, body: LabelPoolCreate) -> LabelPoolOut:
    """Create a pool (starts empty at version 1); 409 on a name collision with an active pool.
    ``auto_label = false`` creates a **manual pool** (R3): the LLM never labels it."""
    if await _pool_name_taken(session, body.name):
        raise _conflict(f"a pool named {body.name!r} already exists")
    pool = LabelPool(
        name=body.name,
        description=body.description,
        guidance=body.guidance,
        auto_label=body.auto_label,
        max_labels_per_paper=body.max_labels_per_paper,
    )
    session.add(pool)
    await session.flush()
    return (await _pools_out(session, [pool]))[0]


async def update_pool(session: AsyncSession, pool_id: UUID, body: LabelPoolUpdate) -> LabelPoolOut:
    """Edit a pool. Changing ``description``/``guidance`` bumps the pool ``version`` and marks its
    ``paper_pool_labelings`` stale; changing ``name``/``max_labels_per_paper``/``auto_label`` does
    not (R3: switching ``auto_label`` stops or resumes LLM labelling but keeps the existing rows).
    404 for an unknown pool, 409 on a name collision or when the pool is archived."""
    pool = await get_pool(session, pool_id)
    if pool.archived_at is not None:
        raise _conflict("label pool is archived")
    if body.name is not None and body.name != pool.name:
        if await _pool_name_taken(session, body.name, exclude_pool_id=pool.id):
            raise _conflict(f"a pool named {body.name!r} already exists")
        pool.name = body.name
    # Only a real change of description/guidance bumps the version (and marks labellings stale).
    description_changed = body.description is not None and body.description != pool.description
    guidance_changed = body.guidance is not None and body.guidance != pool.guidance
    if description_changed:
        pool.description = body.description
    if guidance_changed:
        pool.guidance = body.guidance
    if body.auto_label is not None:
        pool.auto_label = body.auto_label
    if body.max_labels_per_paper is not None:
        pool.max_labels_per_paper = body.max_labels_per_paper
    if description_changed or guidance_changed:
        pool.version += 1
        await session.execute(
            update(PaperPoolLabeling).where(PaperPoolLabeling.pool_id == pool.id).values(stale=True)
        )
    await session.flush()
    # The UPDATE expired the server-side ``updated_at``: reload before rendering.
    await session.refresh(pool)
    return (await _pools_out(session, [pool]))[0]


async def archive_pool(session: AsyncSession, pool_id: UUID) -> LabelPoolOut:
    """Archive a pool: ``archived_at`` is set, the pool stops receiving labellings, its labels
    and review pages stay. 404 for an unknown pool."""
    pool = await get_pool(session, pool_id)
    if pool.archived_at is None:
        pool.archived_at = datetime.now(UTC)
    await session.flush()
    await session.refresh(pool)  # the UPDATE expired the server-side ``updated_at``
    return (await _pools_out(session, [pool]))[0]


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


async def list_pool_labels(
    session: AsyncSession, pool_id: UUID, *, include_merged: bool
) -> list[LabelOut]:
    """The labels of one pool (ordered by name), with paper counts, creator and aliases.
    404 for an unknown pool."""
    pool = await get_pool(session, pool_id)
    stmt = select(Label).where(Label.pool_id == pool.id)
    if not include_merged:
        stmt = stmt.where(Label.merged_into.is_(None))
    labels = list(
        (await session.execute(stmt.order_by(func.lower(Label.name), Label.id))).scalars().all()
    )
    return await _labels_out(session, labels)


async def list_recent_labels(
    session: AsyncSession, *, offset: int, limit: int
) -> LabelListResponse:
    """The "recently created labels" feed (design §6.5c): newest first, offset-paginated."""
    rows = list(
        (
            await session.execute(
                select(Label)
                .order_by(Label.created_at.desc(), Label.id.desc())
                .offset(offset)
                .limit(limit + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > limit
    labels = rows[:limit]
    items = await _labels_out(session, labels)
    return LabelListResponse(items=items, next_cursor=str(offset + limit) if has_more else None)


async def create_label(
    session: AsyncSession,
    body: LabelCreate,
    user_id: UUID,
    *,
    publish: EventPublisher | None = None,
) -> LabelOut:
    """Create a label by hand (``created_by = user``, embedding NULL so T32 embeds it lazily).
    404 for an unknown pool, 409 when the pool is archived or already has the name (label or
    alias, case-insensitive)."""
    pool = await get_pool(session, body.pool_id)
    if pool.archived_at is not None:
        raise _conflict("label pool is archived")
    if await _label_name_taken(session, pool.id, body.name):
        raise _conflict(f"pool {pool.name!r} already has a label or alias named {body.name!r}")
    label = Label(
        pool_id=pool.id,
        name=body.name,
        description=body.description,
        created_by=LabelCreatedBy.USER,
    )
    session.add(label)
    await session.flush()
    if publish is not None:
        await publish(
            LabelCreated(
                label_id=label.id,
                pool_id=pool.id,
                name=label.name,
                created_by=LabelCreatedBy.USER,
            )
        )
    return await _label_out(session, label)


async def get_label(
    session: AsyncSession, label_id: UUID, *, offset: int, limit: int
) -> LabelDetail:
    """One label with its papers (all rows, rejected included, newest assignment first),
    offset-paginated on the papers. 404 for an unknown label."""
    label = await _get_label(session, label_id)
    rows = (
        await session.execute(
            select(PaperLabel, Paper)
            .join(Paper, Paper.id == PaperLabel.paper_id)
            .where(PaperLabel.label_id == label.id)
            .order_by(PaperLabel.created_at.desc(), PaperLabel.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
    ).all()
    has_more = len(rows) > limit
    page = rows[:limit]
    papers = [row.Paper for row in page]
    authors = await authors_by_paper(session, [p.id for p in papers])
    counts = await citing_counts(session, [p.id for p in papers])
    items = await attach_primary_types(
        session,
        [list_item(p, authors.get(p.id, []), citing_count=counts.get(p.id, 0)) for p in papers],
    )
    items = await attach_label_chips(session, items)
    item_by_id = {item.id: item for item in items}
    papers_out = [
        LabeledPaperOut(
            paper=item_by_id[row.Paper.id],
            source=row.PaperLabel.source,
            rejected=row.PaperLabel.rejected,
            confidence=row.PaperLabel.confidence,
            rationale=row.PaperLabel.rationale,
            basis=_basis_of_prompt_version(row.PaperLabel.prompt_version),
        )
        for row in page
    ]
    return LabelDetail(
        label=await _label_out(session, label),
        papers=papers_out,
        next_cursor=str(offset + limit) if has_more else None,
    )


async def _flag_page_for_rebuild(session: AsyncSession, label_id: UUID) -> ReviewPage | None:
    """Mark the label's *existing* review page for a full rebuild at its next manual update (after
    a merge, design §9.5). Never creates a page row: since R2 a label gets a page only when the
    user explicitly builds it, or when a merge hands it the source label's page (see
    :func:`merge_label`). Returns the page row, or ``None`` when the label has none."""
    page = await session.get(ReviewPage, label_id)
    if page is not None:
        page.needs_full_rebuild = True
    return page


async def update_label(session: AsyncSession, label_id: UUID, body: LabelUpdate) -> LabelOut:
    """Rename (the old name becomes an alias; the label is re-embedded lazily) and/or describe a
    label. A rename does not touch the review page (its title comes from the label; a paid full
    rebuild for a cosmetic change is not worth it). 404 for an unknown label,
    409 when the label is merged or the new name collides in the pool."""
    label = await _get_label(session, label_id)
    if label.merged_into is not None:
        raise _conflict("label is merged into another label")
    if body.name is not None and body.name != label.name:
        if await _label_name_taken(session, label.pool_id, body.name, exclude_label_id=label.id):
            raise _conflict(f"pool already has a label or alias named {body.name!r}")
        old_name = label.name
        label.name = body.name
        # The old name becomes an alias (unless the label already carries it).
        own_aliases = (
            (await session.execute(select(LabelAlias).where(LabelAlias.label_id == label.id)))
            .scalars()
            .all()
        )
        if not any(a.alias.lower() == old_name.lower() for a in own_aliases):
            session.add(LabelAlias(label_id=label.id, pool_id=label.pool_id, alias=old_name))
        # The name feeds the embedding: drop it so T32 re-embeds lazily.
        label.embedding = None
        label.embedding_model = None
    if body.description is not None and body.description != label.description:
        label.description = body.description
        # The description feeds the embedding too.
        label.embedding = None
        label.embedding_model = None
    await session.flush()
    await session.refresh(label)  # the UPDATE expired the server-side ``updated_at``
    return await _label_out(session, label)


async def merge_label(
    session: AsyncSession,
    label_id: UUID,
    into: UUID,
    user_id: UUID,
    *,
    publish: EventPublisher | None = None,
) -> LabelOut:
    """Merge label X into Y (design §9.5), all in the caller's transaction. Returns Y.

    404 for unknown labels (or a merged target), 422 when ``into`` is X, 409 when the labels are
    in different pools or X is already merged."""
    x = await _get_label(session, label_id)
    if into == x.id:
        raise _unprocessable("cannot merge a label into itself")
    y = await _get_label(session, into)
    if y.merged_into is not None:
        raise _not_found("target label is merged into another label")
    if x.merged_into is not None:
        raise _conflict("label is already merged into another label")
    if x.pool_id != y.pool_id:
        raise _conflict("labels belong to different pools")

    # 1. Repoint X's paper_labels to Y, per (paper, source). On a conflict Y's row is kept, but
    #    the higher confidence wins for LLM rows and a human non-rejected row wins over a
    #    rejected one; X's conflicting row is deleted.
    x_rows = (
        (await session.execute(select(PaperLabel).where(PaperLabel.label_id == x.id)))
        .scalars()
        .all()
    )
    for row in x_rows:
        existing = (
            (
                await session.execute(
                    select(PaperLabel).where(
                        PaperLabel.paper_id == row.paper_id,
                        PaperLabel.label_id == y.id,
                        PaperLabel.source == row.source,
                    )
                )
            )
            .scalars()
            .first()
        )
        if existing is None:
            row.label_id = y.id
            continue
        if row.source is PaperLabelSource.LLM:
            if row.confidence is not None and (
                existing.confidence is None or row.confidence > existing.confidence
            ):
                existing.confidence = row.confidence
                existing.rationale = row.rationale
        elif existing.rejected and not row.rejected:
            existing.rejected = False  # a human non-rejected row wins over a rejected one
        await session.delete(row)

    # 2. Move X's aliases to Y (dropping the ones Y already has), and add X's name as an alias.
    x_aliases = (
        (await session.execute(select(LabelAlias).where(LabelAlias.label_id == x.id)))
        .scalars()
        .all()
    )
    y_aliases = (
        (await session.execute(select(LabelAlias).where(LabelAlias.label_id == y.id)))
        .scalars()
        .all()
    )
    y_alias_lowers = {a.alias.lower() for a in y_aliases}
    for alias_row in x_aliases:
        if alias_row.alias.lower() in y_alias_lowers:
            await session.delete(alias_row)
        else:
            alias_row.label_id = y.id
            y_alias_lowers.add(alias_row.alias.lower())
    if x.name.lower() not in y_alias_lowers:
        session.add(LabelAlias(label_id=y.id, pool_id=y.pool_id, alias=x.name))

    # 3. Labels previously merged into X now point at Y (chained merges), then X itself.
    await session.execute(update(Label).where(Label.merged_into == x.id).values(merged_into=y.id))
    x.merged_into = y.id

    # 4. Review page (R2 opt-in: nothing creates a page implicitly). When X had a page and Y has
    #    none, Y inherits X's content as its page via a `merge` revision, flagged for a full
    #    rebuild on its next manual update. When Y already has a page, X's page is appended to Y's
    #    revision history (trigger merge, author user) and Y is flagged; Y's content is not
    #    rewritten. X's revisions are never deleted.
    x_page = await session.get(ReviewPage, x.id)
    y_page = await _flag_page_for_rebuild(session, y.id)
    if x_page is not None:
        if y_page is None:
            from paperz.reviews.store import write_save

            y_page, revision = await write_save(
                session,
                label_id=y.id,
                content_md=x_page.content_md,
                author=ReviewAuthor.USER,
                user_id=user_id,
                trigger=ReviewTrigger.MERGE,
                model=None,
                now=datetime.now(UTC),
            )
            y_page.needs_full_rebuild = True
        else:
            revision = ReviewPageRevision(
                label_id=y.id,
                content_md=x_page.content_md,
                author=ReviewAuthor.USER,
                user_id=user_id,
                trigger=ReviewTrigger.MERGE,
            )
            session.add(revision)
        await session.flush()
        if publish is not None:
            await publish(
                ReviewPageUpdated(label_id=y.id, revision_id=revision.id, author=ReviewAuthor.USER)
            )
    await session.flush()
    await session.refresh(y)  # the flush may have expired server-side columns
    return await _label_out(session, y)


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


async def add_paper_label(
    session: AsyncSession,
    paper_id: UUID,
    body: PaperLabelAddRequest,
    user_id: UUID,
    *,
    publish: EventPublisher | None = None,
) -> PaperLabelOut:
    """Put a label on a paper as a human (``source = human``, ``rejected = false``; reprocessing
    never removes it — a rejected human row is flipped back instead). The body references an
    existing ``label_id`` or creates a label from ``pool_id`` + ``name``. 404 for an unknown
    paper/label/pool, 409 when the paper already carries the label (as a human)."""
    paper = await _get_paper(session, paper_id)
    if body.label_id is not None:
        label = await _resolve_merged(session, await _get_label(session, body.label_id))
    else:
        assert body.pool_id is not None and body.name is not None  # schema validator
        pool = await get_pool(session, body.pool_id)
        if pool.archived_at is not None:
            raise _conflict("label pool is archived")
        if await _label_name_taken(session, pool.id, body.name):
            raise _conflict(f"pool {pool.name!r} already has a label or alias named {body.name!r}")
        label = Label(
            pool_id=pool.id,
            name=body.name,
            description=body.description,
            created_by=LabelCreatedBy.USER,
        )
        session.add(label)
        await session.flush()
        if publish is not None:
            await publish(
                LabelCreated(
                    label_id=label.id,
                    pool_id=pool.id,
                    name=label.name,
                    created_by=LabelCreatedBy.USER,
                )
            )
    human = (
        (
            await session.execute(
                select(PaperLabel).where(
                    PaperLabel.paper_id == paper.id,
                    PaperLabel.label_id == label.id,
                    PaperLabel.source == PaperLabelSource.HUMAN,
                )
            )
        )
        .scalars()
        .first()
    )
    if human is not None and not human.rejected:
        raise _conflict("paper already carries this label")
    if human is None:
        human = PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.HUMAN)
        session.add(human)
    human.rejected = False
    await session.flush()
    pool = await get_pool(session, label.pool_id)
    return PaperLabelOut(
        label_id=label.id,
        name=label.name,
        pool_id=pool.id,
        pool_name=pool.name,
        source=PaperLabelSource.HUMAN,
        rejected=False,
    )


async def remove_paper_label(session: AsyncSession, paper_id: UUID, label_id: UUID) -> None:
    """Remove a label from a paper as a human: when a human non-rejected row exists and no LLM
    row does, the row is deleted; otherwise the human row is set/created with ``rejected = true``
    (the LLM never re-adds it, and the stored LLM suggestion stays visible). 404 for an unknown
    paper or label."""
    paper = await _get_paper(session, paper_id)
    label = await _resolve_merged(session, await _get_label(session, label_id))

    async def _row(source: PaperLabelSource) -> PaperLabel | None:
        return (
            (
                await session.execute(
                    select(PaperLabel).where(
                        PaperLabel.paper_id == paper.id,
                        PaperLabel.label_id == label.id,
                        PaperLabel.source == source,
                    )
                )
            )
            .scalars()
            .first()
        )

    human = await _row(PaperLabelSource.HUMAN)
    llm = await _row(PaperLabelSource.LLM)
    if human is not None and not human.rejected and llm is None:
        await session.delete(human)
    else:
        if human is None:
            human = PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.HUMAN)
            session.add(human)
        human.rejected = True
    await session.flush()


async def paper_label_pools_out(session: AsyncSession, paper_id: UUID) -> list[PaperLabelPoolOut]:
    """``PaperDetail.labels``: the paper's labels grouped by pool. Effective labels appear once
    (a human non-rejected row wins over the LLM row); a label a human removed appears with
    ``rejected = true``, carrying the stored LLM suggestion (source/confidence/rationale/basis)
    when there is one, so the UI can offer "re-add"."""
    rows = (
        await session.execute(
            select(PaperLabel, Label, LabelPool)
            .join(Label, Label.id == PaperLabel.label_id)
            .join(LabelPool, LabelPool.id == Label.pool_id)
            .where(PaperLabel.paper_id == paper_id)
            .order_by(
                func.lower(LabelPool.name),
                LabelPool.id,
                func.lower(Label.name),
                Label.id,
            )
        )
    ).all()
    by_pool: dict[UUID, tuple[LabelPool, list[tuple[PaperLabel, Label]]]] = {}
    for pl, label, pool in rows:
        entry = by_pool.setdefault(pool.id, (pool, []))
        entry[1].append((pl, label))
    out: list[PaperLabelPoolOut] = []
    for _pool_id, (pool, entries) in by_pool.items():
        by_label: dict[UUID, dict[PaperLabelSource, PaperLabel]] = {}
        label_by_id: dict[UUID, Label] = {}
        for pl, label in entries:
            by_label.setdefault(label.id, {})[pl.source] = pl
            label_by_id[label.id] = label
        labels_out: list[PaperLabelOut] = []
        for label_id, sources in by_label.items():
            label = label_by_id[label_id]
            human = sources.get(PaperLabelSource.HUMAN)
            llm = sources.get(PaperLabelSource.LLM)
            if human is not None and not human.rejected:
                labels_out.append(
                    PaperLabelOut(
                        label_id=label.id,
                        name=label.name,
                        pool_id=pool.id,
                        pool_name=pool.name,
                        source=PaperLabelSource.HUMAN,
                        rejected=False,
                    )
                )
            elif human is not None and human.rejected:
                # Removed by a human: carry the stored LLM suggestion when there is one.
                if llm is not None:
                    labels_out.append(
                        PaperLabelOut(
                            label_id=label.id,
                            name=label.name,
                            pool_id=pool.id,
                            pool_name=pool.name,
                            source=PaperLabelSource.LLM,
                            rejected=True,
                            confidence=llm.confidence,
                            rationale=llm.rationale,
                            basis=_basis_of_prompt_version(llm.prompt_version),
                        )
                    )
                else:
                    labels_out.append(
                        PaperLabelOut(
                            label_id=label.id,
                            name=label.name,
                            pool_id=pool.id,
                            pool_name=pool.name,
                            source=PaperLabelSource.HUMAN,
                            rejected=True,
                        )
                    )
            elif llm is not None:
                labels_out.append(
                    PaperLabelOut(
                        label_id=label.id,
                        name=label.name,
                        pool_id=pool.id,
                        pool_name=pool.name,
                        source=PaperLabelSource.LLM,
                        rejected=False,
                        confidence=llm.confidence,
                        rationale=llm.rationale,
                        basis=_basis_of_prompt_version(llm.prompt_version),
                    )
                )
        out.append(PaperLabelPoolOut(pool_id=pool.id, pool_name=pool.name, labels=labels_out))
    return out


async def attach_label_chips(
    session: AsyncSession, items: list[PaperListItem]
) -> list[PaperListItem]:
    """Set the label chips on each library row in place (one query for the whole page, no N+1).
    Chips are the paper's effective (non-rejected) labels."""
    paper_ids = [item.id for item in items]
    if not paper_ids:
        return items
    rows = (
        await session.execute(
            select(PaperLabel.paper_id, Label.id, Label.name, Label.pool_id)
            .join(Label, Label.id == PaperLabel.label_id)
            .where(PaperLabel.paper_id.in_(paper_ids), _effective_rows())
            .order_by(func.lower(Label.name), Label.id)
        )
    ).all()
    chips: dict[UUID, list[PaperLabelChip]] = defaultdict(list)
    for paper_id, label_id, name, pool_id in rows:
        chips[paper_id].append(PaperLabelChip(label_id=label_id, name=name, pool_id=pool_id))
    for item in items:
        item.labels = chips.get(item.id, [])
    return items


# --------------------------------------------------------------------------- labelling backfill
# ---------------------------------------------------------------------------


async def backfill_pool_papers(session: AsyncSession, pool: LabelPool) -> list[Paper]:
    """The papers the labelling backfill of ``pool`` covers: parsed papers (they carry a PDF)
    plus parked ``needs_pdf`` papers with a usable abstract (the U2 ``ABSTRACT_MIN_CHARS``
    threshold), whose labelling for this pool is not current (missing, stale, or an older pool
    version / prompt version / basis), and that do not have a queued/running item (parked items
    are reused by the enqueuer)."""
    # Lazy imports: the analyze package pulls in litellm (see _basis_of_prompt_version).
    from paperz.pipeline.steps.analyze.classify_type import ABSTRACT_MIN_CHARS
    from paperz.pipeline.steps.analyze.currency import (
        basis_of_prompt_version,
        session_prompt_version,
    )

    usable_abstract = and_(
        Paper.abstract.is_not(None),
        func.length(func.btrim(Paper.abstract)) >= ABSTRACT_MIN_CHARS,
    )
    eligible = or_(
        Paper.pdf_status.in_([PdfStatus.FOUND, PdfStatus.UPLOADED]),
        and_(Paper.status == PaperStatus.NEEDS_PDF, usable_abstract),
    )
    papers = (
        (await session.execute(select(Paper).where(eligible).order_by(Paper.created_at, Paper.id)))
        .scalars()
        .all()
    )
    if not papers:
        return []
    paper_ids = [p.id for p in papers]

    labelling_rows = (
        (
            await session.execute(
                select(PaperPoolLabeling).where(
                    PaperPoolLabeling.pool_id == pool.id,
                    PaperPoolLabeling.paper_id.in_(paper_ids),
                )
            )
        )
        .scalars()
        .all()
    )
    labelling_by_paper = {row.paper_id: row for row in labelling_rows}
    expected_template = parse_prompt_version(
        await session_prompt_version(session, LlmTask.LABEL_PAPER)
    )

    def is_current(paper: Paper) -> bool:
        row = labelling_by_paper.get(paper.id)
        if row is None or row.stale:
            return False
        if row.pool_version != pool.version:
            return False
        if parse_prompt_version(row.prompt_version) != expected_template:
            return False
        expected_basis = (
            ClassificationBasis.ABSTRACT
            if paper.status == PaperStatus.NEEDS_PDF
            else ClassificationBasis.FULL_TEXT
        )
        return basis_of_prompt_version(row.prompt_version) == expected_basis

    # Papers with a queued/running item are skipped (re-claiming a running item would corrupt its
    # run); parked needs_pdf items are reused by the enqueuer's ON CONFLICT path.
    busy_ids = {
        row.paper_id
        for row in (
            await session.execute(
                select(QueueItem.paper_id).where(
                    QueueItem.paper_id.in_(paper_ids),
                    QueueItem.state.in_([QueueItemState.QUEUED, QueueItemState.RUNNING]),
                )
            )
        ).all()
    }
    return [p for p in papers if not is_current(p) and p.id not in busy_ids]


async def _avg_recent_cost(session: AsyncSession, task: LlmTask) -> tuple[float | None, int]:
    """``(average cost, n)`` over the most recent ``llm_usage`` rows of ``task`` (cache hits count
    as their recorded cost); ``(None, 0)`` when there are none."""
    rows = (
        (
            await session.execute(
                select(LlmUsage.cost_usd)
                .where(LlmUsage.task == task, LlmUsage.cost_usd.is_not(None))
                .order_by(LlmUsage.created_at.desc(), LlmUsage.id.desc())
                .limit(RECENT_USAGE_ROWS)
            )
        )
        .scalars()
        .all()
    )
    costs = [float(c) for c in rows if c is not None]
    if not costs:
        return None, 0
    return sum(costs) / len(costs), len(costs)


#: Appended to every backfill ``basis``: a run restricted to the ``label`` sub-step still labels
#: every *active auto-labelled* pool whose labelling is not current (T32 runs one call per such
#: pool; manual pools are skipped, R3).
BACKFILL_NOTE = (
    "; one run labels every active auto-labelled pool whose labelling is not current, "
    "not only this pool"
)


async def estimate_label_backfill(session: AsyncSession, papers: int) -> tuple[float | None, str]:
    """``(estimated_cost_usd, basis)`` for the backfill of ``papers`` papers: one ``label_paper``
    call per paper, priced at the average of the recent ``label_paper`` ``llm_usage`` rows, else of
    the recent ``classify_type`` rows (similar size); ``None`` when neither exists."""
    avg, n = await _avg_recent_cost(session, LlmTask.LABEL_PAPER)
    task = LlmTask.LABEL_PAPER
    if avg is None:
        avg, n = await _avg_recent_cost(session, LlmTask.CLASSIFY_TYPE)
        task = LlmTask.CLASSIFY_TYPE
    if avg is None:
        basis = (
            f"{papers} papers x 1 label_paper call each; no label_paper or classify_type cost "
            f"data in llm_usage yet, cost not estimated"
        )
        return None, basis + BACKFILL_NOTE
    basis = (
        f"{papers} papers x 1 call x {avg:.4f} USD average cost per {task.value} call "
        f"(n={n} recent calls in llm_usage)"
    )
    return papers * avg, basis + BACKFILL_NOTE


async def enqueue_label_backfill(
    session: AsyncSession, papers: list[Paper], *, enqueued_by: UUID | None
) -> int:
    """Enqueue one ``reprocess`` item per paper restricted to the ``label`` analysis sub-step
    (``steps = [analyze]``, ``queue_items.analysis_substeps = [label]``, priority 80); parked
    needs_pdf items are reused by the enqueuer. Returns how many items were enqueued."""
    enqueued = 0
    for paper in papers:
        await enqueue_reprocess(
            session,
            paper_id=paper.id,
            depth=paper.min_depth,
            steps=[StepName.ANALYZE],
            substeps=[AnalysisSubstepName.LABEL],
            enqueued_by=enqueued_by,
        )
        enqueued += 1
    return enqueued


async def label_pool_papers(
    session: AsyncSession,
    pool_id: UUID,
    *,
    estimate_only: bool,
    user_id: UUID,
) -> LabelPapersResponse:
    """``POST /label-pools/{id}/label-papers``: estimate the backfill, or enqueue it.
    404 for an unknown pool, 409 when the pool is archived or **manual** (R3, ``auto_label =
    false``): the LLM never labels a manual pool, so there is nothing to backfill — its labels
    are put on papers by hand."""
    pool = await get_pool(session, pool_id)
    if pool.archived_at is not None:
        raise _conflict("label pool is archived")
    if not pool.auto_label:
        raise _conflict(
            f"pool {pool.name!r} is manual (not labelled by the LLM); "
            "its labels are only put on papers by hand"
        )
    papers = await backfill_pool_papers(session, pool)
    cost, basis = await estimate_label_backfill(session, len(papers))
    enqueued: int | None = None
    if not estimate_only:
        enqueued = await enqueue_label_backfill(session, papers, enqueued_by=user_id)
    return LabelPapersResponse(
        estimate_only=estimate_only,
        papers=len(papers),
        estimated_calls=len(papers),
        estimated_cost_usd=cost,
        basis=basis,
        enqueued=enqueued,
    )
