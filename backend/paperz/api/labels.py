"""Label pools, labels, paper labels and the labelling backfill (design §4.5, §6.5c, §9.5, §11).

Pre-registered by T28 (planning/2026-11-30-sprint-3.md). T30 shipped the schemas
(:mod:`paperz.schemas.labels`) and the route stubs; T33 implements the bodies here on top of
:mod:`paperz.labels.service`. Do not register routers anywhere else.

Every handler requires auth (``CurrentUser``; pools create/update/archive use ``AdminUser``) and
answers 404 for unknown ids, 409 on the documented conflicts, 422 when a merge target is the label
itself. Mutations commit in the route, so the ``paperz_events`` NOTIFY payloads (``LabelCreated``
on a human-created label, ``ReviewPageUpdated`` on a merge) are delivered on commit. Paper-label
routes live under ``/papers/{paper_id}/labels`` (design §11 keeps them on the paper); the label
parts of :mod:`paperz.api.papers` (``PaperDetail.labels``, the library label chips and the
``GET /papers`` label/pool/type filters) are filled by the same service.
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.core.db import get_session
from paperz.labels import service
from paperz.labels.service import LabelsError
from paperz.queue.events import PgEventPublisher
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


def _http_errors[**P, R](func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Translate the service's :class:`LabelsError` into the documented HTTP answer."""

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await func(*args, **kwargs)
        except LabelsError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None

    return wrapper


def _parse_cursor(cursor: str | None) -> int:
    """The paginated endpoints use an opaque offset cursor; invalid -> 422."""
    if cursor is None:
        return 0
    try:
        offset = int(cursor)
    except ValueError:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        ) from None
    if offset < 0:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_CONTENT, detail="invalid cursor"
        )
    return offset


# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


@router.get("/label-pools", response_model=LabelPoolListResponse)
@_http_errors
async def list_label_pools(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    include_archived: Annotated[
        bool,
        Query(description="Also return the archived pools (``archived_at`` set)."),
    ] = False,
) -> LabelPoolListResponse:
    """All label pools, active first then archived, ordered by name, each with its label count."""
    items = await service.list_pools(session, include_archived=include_archived)
    return LabelPoolListResponse(items=items)


@router.post("/label-pools", response_model=LabelPoolOut)
@_http_errors
async def create_label_pool(
    body: LabelPoolCreate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelPoolOut:
    """Create a pool (admin): name, description, guidance, ``auto_label`` and
    ``max_labels_per_paper``; starts empty at version 1. ``auto_label = false`` creates a manual
    pool (R3): the LLM never labels it. 409 when the name collides with an active pool."""
    pool = await service.create_pool(session, body)
    await session.commit()
    return pool


@router.patch("/label-pools/{pool_id}", response_model=LabelPoolOut)
@_http_errors
async def update_label_pool(
    pool_id: UUID,
    body: LabelPoolUpdate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelPoolOut:
    """Edit a pool (admin). Changing ``description``/``guidance`` bumps the pool ``version`` and
    marks its labellings stale; changing ``name``/``max_labels_per_paper``/``auto_label`` does not
    (R3: ``auto_label = false`` makes the pool manual — the LLM stops labelling it but keeps the
    existing rows). 404 for an unknown pool, 409 on a name collision."""
    pool = await service.update_pool(session, pool_id, body)
    await session.commit()
    return pool


@router.post("/label-pools/{pool_id}/archive", response_model=LabelPoolOut)
@_http_errors
async def archive_label_pool(
    pool_id: UUID,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelPoolOut:
    """Archive a pool (admin): ``archived_at`` is set, the pool stops receiving labellings, its
    labels and review pages stay. 404 for an unknown pool."""
    pool = await service.archive_pool(session, pool_id)
    await session.commit()
    return pool


@router.post("/label-pools/{pool_id}/label-papers", response_model=LabelPapersResponse)
@_http_errors
async def label_pool_papers(
    pool_id: UUID,
    body: LabelPapersRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelPapersResponse:
    """The labelling backfill (design §6.5c): ``estimate_only=true`` returns the paper count and
    the cost estimate; ``estimate_only=false`` enqueues one ``reprocess`` queue item per paper
    restricted to the ``label`` sub-step (``queue_items.analysis_substeps = [label]``) and
    returns the number enqueued. 404 for an unknown pool, 409 when the pool is archived or manual
    (R3, ``auto_label = false`` — the LLM never labels a manual pool, so there is nothing to
    backfill)."""
    response = await service.label_pool_papers(
        session, pool_id, estimate_only=body.estimate_only, user_id=user.id
    )
    if not body.estimate_only:
        await session.commit()
    return response


@router.get("/label-pools/{pool_id}/labels", response_model=LabelListResponse)
@_http_errors
async def list_pool_labels(
    pool_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    include_merged: Annotated[
        bool, Query(description="Also return labels merged into another one (``merged_into`` set).")
    ] = False,
) -> LabelListResponse:
    """The labels of one pool with paper counts, creator and aliases, ordered by name.
    404 for an unknown pool."""
    items = await service.list_pool_labels(session, pool_id, include_merged=include_merged)
    return LabelListResponse(items=items)


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


@router.get("/labels/recent", response_model=LabelListResponse)
@_http_errors
async def list_recent_labels(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cursor: Annotated[
        str | None, Query(description="Opaque cursor from a previous response.")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> LabelListResponse:
    """The "recently created labels" feed (design §6.5c): labels created by the LLM or a user,
    newest first, cursor-paginated. Declared before ``/labels/{label_id}`` so ``recent`` is not
    parsed as an id."""
    return await service.list_recent_labels(session, offset=_parse_cursor(cursor), limit=limit)


@router.post("/labels", response_model=LabelOut)
@_http_errors
async def create_label(
    body: LabelCreate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelOut:
    """Create a label by hand in a pool (``created_by = user``). 404 for an unknown pool,
    409 when the pool already has a label or alias with that name."""
    label = await service.create_label(session, body, user.id, publish=PgEventPublisher(session))
    await session.commit()
    return label


@router.get("/labels/{label_id}", response_model=LabelDetail)
@_http_errors
async def get_label(
    label_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    cursor: Annotated[str | None, Query(description="Opaque cursor for the papers list.")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> LabelDetail:
    """One label with its papers (each with source/confidence/rationale/basis), cursor-paginated
    on the papers. 404 for an unknown label."""
    return await service.get_label(session, label_id, offset=_parse_cursor(cursor), limit=limit)


@router.patch("/labels/{label_id}", response_model=LabelOut)
@_http_errors
async def update_label(
    label_id: UUID,
    body: LabelUpdate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelOut:
    """Rename (the old name becomes an alias) and/or describe a label. 404 for an unknown
    label, 409 on a name collision in the pool."""
    label = await service.update_label(session, label_id, body)
    await session.commit()
    return label


@router.post("/labels/{label_id}/merge", response_model=LabelOut)
@_http_errors
async def merge_label(
    label_id: UUID,
    body: LabelMergeRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelOut:
    """Merge label X into Y (design §9.5): repoints X's ``paper_labels`` to Y (human rows win
    on conflicts), adds X's names as aliases of Y, sets ``X.merged_into = Y``, appends X's
    review page to Y's revision history and marks Y for a full rebuild. Returns Y.
    404 for unknown labels, 422 when ``into`` is X."""
    label = await service.merge_label(
        session, label_id, body.into, user.id, publish=PgEventPublisher(session)
    )
    await session.commit()
    return label


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


@router.post("/papers/{paper_id}/labels", response_model=PaperLabelOut)
@_http_errors
async def add_paper_label(
    paper_id: UUID,
    body: PaperLabelAddRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperLabelOut:
    """Put a label on a paper as a human (``source = human``; reprocessing never removes it).
    The body either references an existing ``label_id`` or creates a new label from
    ``pool_id`` + ``name``. 404 for an unknown paper/label/pool, 409 when the paper already
    carries the label."""
    out = await service.add_paper_label(
        session, paper_id, body, user.id, publish=PgEventPublisher(session)
    )
    await session.commit()
    return out


@router.delete("/papers/{paper_id}/labels/{label_id}", status_code=http_status.HTTP_204_NO_CONTENT)
@_http_errors
async def remove_paper_label(
    paper_id: UUID,
    label_id: UUID,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Remove a label from a paper as a human: writes the ``paper_labels`` human row with
    ``rejected = true`` (the LLM never re-adds it; the stored LLM suggestion stays visible in
    ``PaperDetail.labels`` so the UI can offer "re-add"). 204 on success, 404 for an unknown
    paper or label."""
    await service.remove_paper_label(session, paper_id, label_id)
    await session.commit()
