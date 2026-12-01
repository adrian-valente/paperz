"""Live literature review pages, revisions, rebuilds and the review schedule (design §4.5,
§6.8, §11).

Implemented by T34 (review page engine, planning/2026-11-30-sprint-3.md): the route bodies call
:mod:`paperz.reviews.service`, the page routes live under ``/labels/{label_id}/review`` (design
§11 sketch), the global status and schedule under ``/reviews``. The build itself runs on the
worker's ``maintenance`` lane (see :mod:`paperz.reviews.engine` and :mod:`paperz.worker`);
``POST .../rebuild`` with ``estimate_only=false`` only creates the ``review_build_runs`` row and
defers the job.

Permissions: reading a page, its revisions, editing/restoring, rebuild and the status are for any
signed-in user; ``PUT /reviews/schedule`` is admin-only.
"""

import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.contracts.labels import ReviewSchedule
from paperz.contracts.llm import PromptRepo
from paperz.core.db import get_session
from paperz.llm.pg_repos import PgPromptRepo
from paperz.reviews import service
from paperz.reviews.jobs import PgReviewJobDeferrer, ReviewJobDeferrer
from paperz.schemas.reviews import (
    ReviewPageOut,
    ReviewPageSaveResponse,
    ReviewPageUpdate,
    ReviewRebuildRequest,
    ReviewRebuildResponse,
    ReviewRevisionListResponse,
    ReviewRevisionOut,
    ReviewStatusOut,
)

logger = logging.getLogger("paperz.api.reviews")

router = APIRouter(tags=["reviews"])


def _not_found(label_id: UUID) -> HTTPException:
    return HTTPException(
        status_code=http_status.HTTP_404_NOT_FOUND, detail=f"label {label_id} not found"
    )


async def get_review_prompts(request: Request) -> PromptRepo:
    """The prompt repo for the rebuild estimate (the active ``prompt_templates`` rows)."""
    return PgPromptRepo(request.app.state.sessionmaker)


async def get_review_deferrer(request: Request) -> ReviewJobDeferrer:
    """The maintenance-queue deferrer, built once and cached on ``app.state`` (the API process
    has no Procrastinate worker; deferring only inserts a job row — see
    :class:`paperz.reviews.jobs.PgReviewJobDeferrer`)."""
    app = request.app
    deferrer = getattr(app.state, "review_job_deferrer", None)
    if deferrer is None:
        deferrer = PgReviewJobDeferrer(app.state.settings)
        app.state.review_job_deferrer = deferrer
    return deferrer


# --------------------------------------------------------------------------- the page
# ---------------------------------------------------------------------------


@router.get("/labels/{label_id}/review", response_model=ReviewPageOut)
async def get_review_page(
    label_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewPageOut:
    """One label's live review page (design §6.8): the Markdown content, who/when it was last
    updated, the build watermarks, the pending papers count and ``needs_full_rebuild``.
    404 for an unknown label (a label without a page yet returns an empty page with
    ``pending_papers`` = its paper count)."""
    page = await service.get_page_out(session, label_id)
    if page is None:
        raise _not_found(label_id)
    return page


@router.put("/labels/{label_id}/review", response_model=ReviewPageSaveResponse)
async def put_review_page(
    label_id: UUID,
    body: ReviewPageUpdate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewPageSaveResponse:
    """Save a human edit of the page (design §6.8 "last write wins"): writes the page and a
    ``review_page_revisions`` row (trigger ``edit``, author ``user``) and returns the new
    revision plus ``overwrote_newer`` (true when ``base_updated_at`` was older than the previous
    ``updated_at``). An LLM build running concurrently is discarded rather than overwriting the
    human edit. 404 for an unknown label."""
    response = await service.save_page(
        session,
        label_id=label_id,
        content_md=body.content_md,
        base_updated_at=body.base_updated_at,
        user_id=user.id,
        now=datetime.now(UTC),
    )
    if response is None:
        raise _not_found(label_id)
    await session.commit()
    return response


# --------------------------------------------------------------------------- revisions
# ---------------------------------------------------------------------------


@router.get("/labels/{label_id}/review/revisions", response_model=ReviewRevisionListResponse)
async def list_review_revisions(
    label_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ReviewRevisionListResponse:
    """The page's revision history, newest first, cursor-paginated, without content.
    404 for an unknown label; 422 for a malformed cursor."""
    try:
        response = await service.list_revisions(session, label_id, cursor, limit)
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY, detail="malformed cursor"
        ) from None
    if response is None:
        raise _not_found(label_id)
    return response


@router.get("/labels/{label_id}/review/revisions/{revision_id}", response_model=ReviewRevisionOut)
async def get_review_revision(
    label_id: UUID,
    revision_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewRevisionOut:
    """One revision with its content (for the diff view). 404 for an unknown label/revision."""
    revision = await service.get_revision(session, label_id, revision_id)
    if revision is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"revision {revision_id} not found for label {label_id}",
        )
    return revision


@router.post(
    "/labels/{label_id}/review/revisions/{revision_id}/restore",
    response_model=ReviewPageSaveResponse,
)
async def restore_review_revision(
    label_id: UUID,
    revision_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewPageSaveResponse:
    """Restore an older revision: the page becomes that revision's content and a new revision
    is written (trigger ``restore``, author ``user``), so restores are undoable too.
    404 for an unknown label/revision."""
    response = await service.restore_revision(
        session, label_id=label_id, revision_id=revision_id, user_id=user.id, now=datetime.now(UTC)
    )
    if response is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"revision {revision_id} not found for label {label_id}",
        )
    await session.commit()
    return response


# --------------------------------------------------------------------------- rebuilds
# ---------------------------------------------------------------------------


@router.post("/labels/{label_id}/review/rebuild", response_model=ReviewRebuildResponse)
async def rebuild_review_page(
    label_id: UUID,
    body: ReviewRebuildRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    prompts: Annotated[PromptRepo, Depends(get_review_prompts)],
    deferrer: Annotated[ReviewJobDeferrer, Depends(get_review_deferrer)],
) -> ReviewRebuildResponse:
    """The "rebuild now" button (design §6.8): ``estimate_only=true`` returns the papers count,
    estimated calls and cost of the build (the prompts are rendered for real and priced with the
    configured model); ``estimate_only=false`` creates the ``review_build_runs`` row, defers the
    build (incremental or full) as a job on the maintenance queue and returns its run id.
    404 for an unknown label."""
    if body.estimate_only:
        response = await service.estimate_rebuild_route(
            session, prompts, label_id=label_id, mode=body.mode
        )
    else:
        # Create the run row and COMMIT it before deferring the job: the worker must never pick
        # up a review-build job whose run row is not committed yet (it would race the insert).
        response = await service.request_rebuild(
            session, label_id=label_id, mode=body.mode, now=datetime.now(UTC)
        )
        if response is None or response.run_id is None:
            raise _not_found(label_id)
        run_id = response.run_id
        await session.commit()
        try:
            await deferrer.defer_review_build(run_id=run_id, label_id=label_id, mode=body.mode)
        except Exception as exc:
            # compensate: the run row is committed, so record the failure on it instead of
            # leaving an unfinished run (and the manual rebuild is reported as failed)
            logger.warning("could not defer review build for label %s: %s", label_id, exc)
            await service.mark_run_unfinished(
                session,
                run_id=run_id,
                error=f"could not enqueue the review build job: {exc}",
                now=datetime.now(UTC),
            )
            await session.commit()
            raise HTTPException(
                status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="the review build could not be enqueued",
            ) from exc
    if response is None:
        raise _not_found(label_id)
    return response


# --------------------------------------------------------------------------- status and schedule
# ---------------------------------------------------------------------------


@router.get("/reviews/status", response_model=ReviewStatusOut)
async def get_review_status(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewStatusOut:
    """The review schedule, the last and next nightly run, the labels pending an update and the
    last run's cost (design §6.8; shown on the admin labels page)."""
    return await service.get_status(session, datetime.now(UTC))


@router.put("/reviews/schedule", response_model=ReviewSchedule)
async def put_review_schedule(
    body: ReviewSchedule,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReviewSchedule:
    """Set the nightly review schedule (admin): the stored ``reviews.schedule`` settings value
    (``enabled``, local ``hour``, ``timezone``). Takes effect without a restart — the worker's
    periodic tick re-reads it. 422 for an unknown timezone."""
    response = await service.put_schedule(session, body)
    await session.commit()
    return response
