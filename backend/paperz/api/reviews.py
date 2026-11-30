"""Live literature review pages, revisions, rebuilds and the review schedule (design §4.5,
§6.8, §11).

Pre-registered by T28 (planning/2026-11-30-sprint-3.md). T30 ships the schemas
(:mod:`paperz.schemas.reviews`) and these route stubs; T34 implements the bodies. Do not
register routers anywhere else.

Stub style: every handler requires auth (``CurrentUser``; the schedule update uses ``AdminUser``)
and answers **501** with the implementing task in ``detail`` — the paths, request and response
models, query parameters and status codes are the contract, so the frontend (T35) and T34 build
against them now. The page routes live under ``/labels/{label_id}/review`` (design §11 sketch);
the global status and schedule under ``/reviews``.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http_status

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.contracts.labels import ReviewSchedule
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

router = APIRouter(tags=["reviews"])


def _t34() -> HTTPException:
    """The stub answer: this router is implemented by T34 (review engine)."""
    return HTTPException(
        status_code=http_status.HTTP_501_NOT_IMPLEMENTED,
        detail="implemented by T34 (review page engine, planning/2026-11-30-sprint-3.md)",
    )


# --------------------------------------------------------------------------- the page
# ---------------------------------------------------------------------------


@router.get("/labels/{label_id}/review", response_model=ReviewPageOut)
async def get_review_page(label_id: UUID, user: CurrentUser) -> ReviewPageOut:
    """One label's live review page (design §6.8): the Markdown content, who/when it was last
    updated, the build watermarks, the pending papers count and ``needs_full_rebuild``.
    404 for an unknown label (a label without a page yet returns an empty page with
    ``pending_papers`` = its paper count). T30 stub: 501."""
    raise _t34()


@router.put("/labels/{label_id}/review", response_model=ReviewPageSaveResponse)
async def put_review_page(
    label_id: UUID, body: ReviewPageUpdate, user: CurrentUser
) -> ReviewPageSaveResponse:
    """Save a human edit of the page (design §6.8 "last write wins"): writes the page and a
    ``review_page_revisions`` row (trigger ``edit``, author ``user``) and returns the new
    revision plus ``overwrote_newer`` (true when ``base_updated_at`` was older than the previous
    ``updated_at``). An LLM build running concurrently is discarded rather than overwriting the
    human edit. 404 for an unknown label. T30 stub: 501."""
    raise _t34()


# --------------------------------------------------------------------------- revisions
# ---------------------------------------------------------------------------


@router.get("/labels/{label_id}/review/revisions", response_model=ReviewRevisionListResponse)
async def list_review_revisions(
    label_id: UUID,
    user: CurrentUser,
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> ReviewRevisionListResponse:
    """The page's revision history, newest first, cursor-paginated, without content.
    404 for an unknown label. T30 stub: 501."""
    raise _t34()


@router.get("/labels/{label_id}/review/revisions/{revision_id}", response_model=ReviewRevisionOut)
async def get_review_revision(
    label_id: UUID, revision_id: UUID, user: CurrentUser
) -> ReviewRevisionOut:
    """One revision with its content (for the diff view). 404 for an unknown label/revision.
    T30 stub: 501."""
    raise _t34()


@router.post(
    "/labels/{label_id}/review/revisions/{revision_id}/restore",
    response_model=ReviewPageSaveResponse,
)
async def restore_review_revision(
    label_id: UUID, revision_id: UUID, user: CurrentUser
) -> ReviewPageSaveResponse:
    """Restore an older revision: the page becomes that revision's content and a new revision
    is written (trigger ``restore``, author ``user``), so restores are undoable too.
    404 for an unknown label/revision. T30 stub: 501."""
    raise _t34()


# --------------------------------------------------------------------------- rebuilds
# ---------------------------------------------------------------------------


@router.post("/labels/{label_id}/review/rebuild", response_model=ReviewRebuildResponse)
async def rebuild_review_page(
    label_id: UUID, body: ReviewRebuildRequest, user: CurrentUser
) -> ReviewRebuildResponse:
    """The "rebuild now" button (design §6.8): ``estimate_only=true`` returns the papers count,
    estimated calls and cost of the build; ``estimate_only=false`` defers the build (incremental
    or full) as a job on the maintenance queue and returns its ``review_build_runs`` id.
    404 for an unknown label. T30 stub: 501."""
    raise _t34()


# --------------------------------------------------------------------------- status and schedule
# ---------------------------------------------------------------------------


@router.get("/reviews/status", response_model=ReviewStatusOut)
async def get_review_status(user: CurrentUser) -> ReviewStatusOut:
    """The review schedule, the last and next nightly run, the labels pending an update and the
    last run's cost (design §6.8; shown on the admin labels page). T30 stub: 501."""
    raise _t34()


@router.put("/reviews/schedule", response_model=ReviewSchedule)
async def put_review_schedule(body: ReviewSchedule, user: AdminUser) -> ReviewSchedule:
    """Set the nightly review schedule (admin): the stored ``reviews.schedule`` settings value
    (``enabled``, local ``hour``, ``timezone``). Takes effect without a restart — the worker's
    periodic tick re-reads it. 422 for an unknown timezone. T30 stub: 501."""
    raise _t34()
