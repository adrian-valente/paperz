"""Label pools, labels, paper labels and the labelling backfill (design §4.5, §6.5c, §9.5, §11).

Pre-registered by T28 (planning/2026-11-30-sprint-3.md). T30 ships the schemas
(:mod:`paperz.schemas.labels`) and these route stubs; T33 implements the bodies. Do not
register routers anywhere else.

Stub style: every handler requires auth (``CurrentUser``; pools create/update/archive use
``AdminUser``) and answers **501** with the implementing task in ``detail`` — the paths, request
and response models, query parameters and status codes are the contract, so the frontend (T35)
and T33 build against them now. Paper-label routes live under ``/papers/{paper_id}/labels``
(design §11 keeps them on the paper); T33 also fills ``PaperDetail.labels``, the library label
chips and the ``GET /papers`` label/pool/type filters in :mod:`paperz.api.papers`.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query
from fastapi import status as http_status

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.schemas.labels import (
    LabelCreate,
    LabelDetail,
    LabelListResponse,
    LabelMergeRequest,
    LabelOut,
    LabelPapersRequest,
    LabelPapersResponse,
    LabelPoolCreate,
    LabelPoolListResponse,
    LabelPoolOut,
    LabelPoolUpdate,
    LabelUpdate,
    PaperLabelAddRequest,
)
from paperz.schemas.papers import PaperLabelOut

router = APIRouter(tags=["labels"])


def _t33() -> HTTPException:
    """The stub answer: this router is implemented by T33 (labels service and API)."""
    return HTTPException(
        status_code=http_status.HTTP_501_NOT_IMPLEMENTED,
        detail="implemented by T33 (labels service and API, planning/2026-11-30-sprint-3.md)",
    )


# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


@router.get("/label-pools", response_model=LabelPoolListResponse)
async def list_label_pools(
    user: CurrentUser,
    include_archived: Annotated[
        bool,
        Query(description="Also return the archived pools (``archived_at`` set)."),
    ] = False,
) -> LabelPoolListResponse:
    """All label pools, active first then archived, ordered by name, each with its label count.
    T30 stub: 501."""
    raise _t33()


@router.post("/label-pools", response_model=LabelPoolOut)
async def create_label_pool(body: LabelPoolCreate, user: AdminUser) -> LabelPoolOut:
    """Create a pool (admin): name, description, guidance and ``max_labels_per_paper``; starts
    empty at version 1. 409 when the name collides with an active pool. T30 stub: 501."""
    raise _t33()


@router.patch("/label-pools/{pool_id}", response_model=LabelPoolOut)
async def update_label_pool(pool_id: UUID, body: LabelPoolUpdate, user: AdminUser) -> LabelPoolOut:
    """Edit a pool (admin). Changing ``description``/``guidance`` bumps the pool ``version`` and
    marks its labellings stale. 404 for an unknown pool, 409 on a name collision. T30 stub: 501."""
    raise _t33()


@router.post("/label-pools/{pool_id}/archive", response_model=LabelPoolOut)
async def archive_label_pool(pool_id: UUID, user: AdminUser) -> LabelPoolOut:
    """Archive a pool (admin): ``archived_at`` is set, the pool stops receiving labellings, its
    labels and review pages stay. 404 for an unknown pool. T30 stub: 501."""
    raise _t33()


@router.post("/label-pools/{pool_id}/label-papers", response_model=LabelPapersResponse)
async def label_pool_papers(
    pool_id: UUID, body: LabelPapersRequest, user: CurrentUser
) -> LabelPapersResponse:
    """The labelling backfill (design §6.5c): ``estimate_only=true`` returns the paper count and
    the cost estimate; ``estimate_only=false`` enqueues one ``reprocess`` queue item per paper
    restricted to the ``label`` sub-step (``queue_items.analysis_substeps = [label]``) and
    returns the number enqueued. 404 for an unknown pool. T30 stub: 501."""
    raise _t33()


@router.get("/label-pools/{pool_id}/labels", response_model=LabelListResponse)
async def list_pool_labels(
    pool_id: UUID,
    user: CurrentUser,
    include_merged: Annotated[
        bool, Query(description="Also return labels merged into another one (``merged_into`` set).")
    ] = False,
) -> LabelListResponse:
    """The labels of one pool with paper counts, creator and aliases, ordered by name.
    404 for an unknown pool. T30 stub: 501."""
    raise _t33()


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


@router.get("/labels/recent", response_model=LabelListResponse)
async def list_recent_labels(
    user: CurrentUser,
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> LabelListResponse:
    """The "recently created labels" feed (design §6.5c): labels created by the LLM or a user,
    newest first, cursor-paginated. Declared before ``/labels/{label_id}`` so ``recent`` is not
    parsed as an id. T30 stub: 501."""
    raise _t33()


@router.post("/labels", response_model=LabelOut)
async def create_label(body: LabelCreate, user: CurrentUser) -> LabelOut:
    """Create a label by hand in a pool (``created_by = user``). 404 for an unknown pool,
    409 when the pool already has a label or alias with that name. T30 stub: 501."""
    raise _t33()


@router.get("/labels/{label_id}", response_model=LabelDetail)
async def get_label(
    label_id: UUID,
    user: CurrentUser,
    cursor: Annotated[str | None, Query(description="Opaque cursor for the papers list.")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> LabelDetail:
    """One label with its papers (each with source/confidence/rationale/basis), cursor-paginated
    on the papers. 404 for an unknown label. T30 stub: 501."""
    raise _t33()


@router.patch("/labels/{label_id}", response_model=LabelOut)
async def update_label(label_id: UUID, body: LabelUpdate, user: CurrentUser) -> LabelOut:
    """Rename (the old name becomes an alias) and/or describe a label. 404 for an unknown
    label, 409 on a name collision in the pool. T30 stub: 501."""
    raise _t33()


@router.post("/labels/{label_id}/merge", response_model=LabelOut)
async def merge_label(label_id: UUID, body: LabelMergeRequest, user: CurrentUser) -> LabelOut:
    """Merge label X into Y (design §9.5): repoints X's ``paper_labels`` to Y (human rows win
    on conflicts), adds X's names as aliases of Y, sets ``X.merged_into = Y``, appends X's
    review page to Y's revision history and marks Y for a full rebuild. Returns Y.
    404 for unknown labels, 422 when ``into`` is X. T30 stub: 501."""
    raise _t33()


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


@router.post("/papers/{paper_id}/labels", response_model=PaperLabelOut)
async def add_paper_label(
    paper_id: UUID, body: PaperLabelAddRequest, user: CurrentUser
) -> PaperLabelOut:
    """Put a label on a paper as a human (``source = human``; reprocessing never removes it).
    The body either references an existing ``label_id`` or creates a new label from
    ``pool_id`` + ``name``. 404 for an unknown paper/label/pool, 409 when the paper already
    carries the label. T30 stub: 501."""
    raise _t33()


@router.delete("/papers/{paper_id}/labels/{label_id}", status_code=http_status.HTTP_204_NO_CONTENT)
async def remove_paper_label(paper_id: UUID, label_id: UUID, user: CurrentUser) -> None:
    """Remove a label from a paper as a human: writes the ``paper_labels`` human row with
    ``rejected = true`` (the LLM never re-adds it; the stored LLM suggestion stays visible in
    ``PaperDetail.labels`` so the UI can offer "re-add"). 204 on success, 404 for an unknown
    paper or label. T30 stub: 501."""
    raise _t33()
