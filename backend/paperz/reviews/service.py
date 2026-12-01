"""API-facing review operations (design §4.5, §6.8, §11; planning sprint 3 T34).

The bodies of the routes in :mod:`paperz.api.reviews`, on the request's session (the route
commits). All writes go through :mod:`paperz.reviews.store` and publish
:class:`~paperz.contracts.events.ReviewPageUpdated` on the same transaction, so the SSE event is
only delivered when the save commits.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models, get_llm_prices
from paperz.contracts.events import ReviewPageUpdated
from paperz.contracts.labels import (
    ReviewAuthor,
    ReviewBuildMode,
    ReviewSchedule,
    ReviewTrigger,
)
from paperz.contracts.llm import PromptRepo
from paperz.models.reviews import ReviewBuildRun, ReviewPageRevision
from paperz.queue.events import publish
from paperz.reviews.engine import estimate_rebuild
from paperz.reviews.queries import get_label, get_page, pending_label_count
from paperz.reviews.schedule import get_review_schedule, next_run_at, set_review_schedule
from paperz.reviews.store import (
    lock_page,
    page_out,
    revision_out,
    revision_summary,
    write_save,
)
from paperz.schemas.reviews import (
    ReviewBuildRunOut,
    ReviewPageOut,
    ReviewPageSaveResponse,
    ReviewRebuildResponse,
    ReviewRevisionListResponse,
    ReviewRevisionOut,
    ReviewStatusOut,
)

__all__ = [
    "decode_revision_cursor",
    "encode_revision_cursor",
    "estimate_rebuild_route",
    "get_page_out",
    "get_revision",
    "get_status",
    "list_revisions",
    "put_schedule",
    "request_rebuild",
    "restore_revision",
    "save_page",
]

#: The revision-list cursor is opaque to clients: ``"<created_at iso>|<revision id>"``.
CURSOR_SEPARATOR = "|"


def encode_revision_cursor(revision: ReviewPageRevision) -> str:
    return f"{revision.created_at.isoformat()}{CURSOR_SEPARATOR}{revision.id}"


def decode_revision_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Parse a cursor produced by :func:`encode_revision_cursor`; raises ``ValueError`` on a
    malformed cursor (the route answers 422)."""
    created_at, _, revision_id = cursor.partition(CURSOR_SEPARATOR)
    return datetime.fromisoformat(created_at), UUID(revision_id)


async def get_page_out(session: AsyncSession, label_id: UUID) -> ReviewPageOut | None:
    """``GET /labels/{id}/review`` — ``None`` when the label does not exist (404)."""
    label = await get_label(session, label_id)
    if label is None:
        return None
    return await page_out(session, label, await get_page(session, label_id))


async def save_page(
    session: AsyncSession,
    *,
    label_id: UUID,
    content_md: str,
    base_updated_at: datetime | None,
    user_id: UUID,
    now: datetime,
) -> ReviewPageSaveResponse | None:
    """``PUT /labels/{id}/review``: a human edit. Last write wins — the save happens even when
    ``base_updated_at`` is older than the stored ``updated_at``, and the response then reports
    ``overwrote_newer = true``. Returns ``None`` when the label does not exist (404)."""
    label = await get_label(session, label_id)
    if label is None:
        return None
    page = await lock_page(session, label_id, now)
    overwrote_newer = (
        base_updated_at is not None
        and page.updated_at is not None
        and base_updated_at < page.updated_at
    )
    page, revision = await write_save(
        session,
        label_id=label_id,
        content_md=content_md,
        author=ReviewAuthor.USER,
        user_id=user_id,
        trigger=ReviewTrigger.EDIT,
        model=None,
        now=now,
        page=page,
    )
    await publish(
        session,
        ReviewPageUpdated(label_id=label_id, revision_id=revision.id, author=ReviewAuthor.USER),
    )
    return ReviewPageSaveResponse(
        revision=revision_out(revision),
        page=await page_out(session, label, page),
        overwrote_newer=overwrote_newer,
    )


async def list_revisions(
    session: AsyncSession, label_id: UUID, cursor: str | None, limit: int
) -> ReviewRevisionListResponse | None:
    """``GET .../revisions``: newest first, cursor-paginated, without content. ``None`` when the
    label does not exist (404)."""
    if await get_label(session, label_id) is None:
        return None
    stmt = (
        select(ReviewPageRevision)
        .where(ReviewPageRevision.label_id == label_id)
        .order_by(ReviewPageRevision.created_at.desc(), ReviewPageRevision.id.desc())
    )
    if cursor is not None:
        created_at, revision_id = decode_revision_cursor(cursor)
        stmt = stmt.where(
            tuple_(ReviewPageRevision.created_at, ReviewPageRevision.id)
            < tuple_(created_at, revision_id)
        )
    rows = list((await session.execute(stmt.limit(limit + 1))).scalars().all())
    next_cursor: str | None = None
    if len(rows) > limit:
        rows = rows[:limit]
        next_cursor = encode_revision_cursor(rows[-1])
    return ReviewRevisionListResponse(
        items=[revision_summary(r) for r in rows], next_cursor=next_cursor
    )


async def get_revision(
    session: AsyncSession, label_id: UUID, revision_id: UUID
) -> ReviewRevisionOut | None:
    """``GET .../revisions/{id}``: one revision with its content. ``None`` for an unknown label
    or revision (404)."""
    revision = await session.get(ReviewPageRevision, revision_id)
    if revision is None or revision.label_id != label_id:
        return None
    return revision_out(revision)


async def restore_revision(
    session: AsyncSession, *, label_id: UUID, revision_id: UUID, user_id: UUID, now: datetime
) -> ReviewPageSaveResponse | None:
    """``POST .../revisions/{id}/restore``: the page becomes the revision's content and a new
    revision is written (trigger ``restore``), so restores are undoable too. ``None`` for an
    unknown label/revision (404)."""
    label = await get_label(session, label_id)
    if label is None:
        return None
    revision = await session.get(ReviewPageRevision, revision_id)
    if revision is None or revision.label_id != label_id:
        return None
    page = await lock_page(session, label_id, now)
    page, new_revision = await write_save(
        session,
        label_id=label_id,
        content_md=revision.content_md,
        author=ReviewAuthor.USER,
        user_id=user_id,
        trigger=ReviewTrigger.RESTORE,
        model=None,
        now=now,
        page=page,
    )
    await publish(
        session,
        ReviewPageUpdated(label_id=label_id, revision_id=new_revision.id, author=ReviewAuthor.USER),
    )
    return ReviewPageSaveResponse(
        revision=revision_out(new_revision),
        page=await page_out(session, label, page),
        overwrote_newer=False,
    )


async def request_rebuild(
    session: AsyncSession,
    *,
    label_id: UUID,
    mode: ReviewBuildMode,
    now: datetime,
) -> ReviewRebuildResponse | None:
    """``POST .../rebuild`` with ``estimate_only=false``: create the ``review_build_runs`` row.
    The route commits it **before** deferring the maintenance-queue job (so the worker can never
    pick up a job whose run row is invisible), and compensates if the defer fails. Returns
    ``None`` for an unknown label (404)."""
    label = await get_label(session, label_id)
    if label is None:
        return None
    run = ReviewBuildRun(trigger=ReviewTrigger.MANUAL, started_at=now)
    session.add(run)
    await session.flush()
    await session.refresh(run)
    return ReviewRebuildResponse(estimate_only=False, mode=mode, run_id=run.id)


async def mark_run_unfinished(
    session: AsyncSession, *, run_id: UUID, error: str, now: datetime
) -> None:
    """Compensation when deferring the build job failed after the run row was committed: record
    the error on the run so it does not linger as an unfinished run."""
    run = await session.get(ReviewBuildRun, run_id)
    if run is not None:
        run.error = error
        run.finished_at = now


async def estimate_rebuild_route(
    session: AsyncSession, prompts: PromptRepo, *, label_id: UUID, mode: ReviewBuildMode
) -> ReviewRebuildResponse | None:
    """``POST .../rebuild`` with ``estimate_only=true``: the rendered-prompt cost estimate.
    ``None`` for an unknown label (404)."""
    models = await get_llm_models(session)
    prices = await get_llm_prices(session)
    return await estimate_rebuild(session, prompts, label_id, mode, models=models, prices=prices)


async def get_status(session: AsyncSession, now: datetime) -> ReviewStatusOut:
    """``GET /reviews/status``: schedule, last run (with cost), next run, pending labels."""
    schedule = await get_review_schedule(session)
    last_run = (
        await session.execute(
            select(ReviewBuildRun)
            .order_by(ReviewBuildRun.started_at.desc(), ReviewBuildRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return ReviewStatusOut(
        schedule=schedule,
        last_run=(
            ReviewBuildRunOut(
                id=last_run.id,
                trigger=last_run.trigger,
                started_at=last_run.started_at,
                finished_at=last_run.finished_at,
                labels_built=last_run.labels_built,
                labels_failed=last_run.labels_failed,
                cost_usd=float(last_run.cost_usd) if last_run.cost_usd is not None else None,
                error=last_run.error,
            )
            if last_run is not None
            else None
        ),
        next_run_at=next_run_at(schedule, now),
        labels_pending=await pending_label_count(session),
        last_run_cost_usd=(
            float(last_run.cost_usd)
            if last_run is not None and last_run.cost_usd is not None
            else None
        ),
    )


async def put_schedule(session: AsyncSession, schedule: ReviewSchedule) -> ReviewSchedule:
    """``PUT /reviews/schedule``: upsert the ``reviews.schedule`` settings row (the route
    commits); the worker's periodic tick re-reads it, so it applies without a restart."""
    await set_review_schedule(session, schedule)
    return schedule
