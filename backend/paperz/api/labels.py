"""Labels, paper labels, the labelling settings and the labelling backfill (design §4.5, §6.5c,
§9.5, §11; follow-up round 2026-12-14: one label vocabulary, no pools).

Schemas in :mod:`paperz.schemas.labels`; the handlers are built on :mod:`paperz.labels.service`.

Every handler requires auth (``CurrentUser``) and answers 404 for unknown ids, 409 on the
documented conflicts, 422 when a merge target is the label itself. Mutations commit in the route,
so the ``paperz_events`` NOTIFY payloads (``LabelCreated`` on a human-created label,
``ReviewPageUpdated`` on a merge) are delivered on commit. Paper-label routes live under
``/papers/{paper_id}/labels`` (design §11 keeps them on the paper); the label parts of
:mod:`paperz.api.papers` (``PaperDetail.labels``, the library label chips and the ``GET /papers``
label/type filters) are filled by the same service.
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import CurrentUser
from paperz.core.db import get_session
from paperz.labels import service
from paperz.labels.service import LabelsError
from paperz.queue.events import PgEventPublisher
from paperz.schemas.labels import (
    LabelCreate,
    LabelDetail,
    LabellingStatus,
    LabellingUpdate,
    LabelListResponse,
    LabelMergeRequest,
    LabelOut,
    LabelPapersRequest,
    LabelPapersResponse,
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


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


@router.get("/labels", response_model=LabelListResponse)
@_http_errors
async def list_labels(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    q: Annotated[
        str | None,
        Query(description="Case-insensitive substring of a label name or alias."),
    ] = None,
    sort: Annotated[
        Literal["usage", "name"],
        Query(description="`usage` (paper count desc, then name) or `name` (A to Z)."),
    ] = "name",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LabelListResponse:
    """The non-merged labels of the vocabulary with paper counts, creator and aliases, filtered
    by ``q`` and ordered by ``sort``, offset-paginated (``total`` is the whole filtered set)."""
    return await service.list_labels(session, q=q, sort=sort, offset=offset, limit=limit)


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
    """Create a label by hand in the vocabulary (``created_by = user``). 409 when the vocabulary
    already has a label or alias with that name."""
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
    label, 409 on a name collision in the vocabulary."""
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
    """Merge label X into Y (design §9.5) — any two labels: repoints X's ``paper_labels`` to Y
    (human rows win on conflicts), adds X's names as aliases of Y, sets ``X.merged_into = Y``,
    appends X's review page to Y's revision history and marks Y for a full rebuild. Returns Y.
    404 for unknown labels, 422 when ``into`` is X."""
    label = await service.merge_label(
        session, label_id, body.into, user.id, publish=PgEventPublisher(session)
    )
    await session.commit()
    return label


# --------------------------------------------------------------------------- labelling settings
# ---------------------------------------------------------------------------


@router.get("/labelling", response_model=LabellingStatus)
@_http_errors
async def get_labelling(
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabellingStatus:
    """The ``labels.labelling`` settings (guidance, budget, version) and the library's labelling
    coverage (``library_papers`` / ``current_papers``)."""
    return await service.get_labelling_status(session)


@router.patch("/labelling", response_model=LabellingStatus)
@_http_errors
async def update_labelling(
    body: LabellingUpdate,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabellingStatus:
    """Edit the labelling guidance and/or the per-paper budget. ``version`` bumps only when a
    value really changed (which marks every labelling stale, so the backfill re-runs them)."""
    status = await service.update_labelling(
        session,
        guidance=body.guidance,
        max_labels_per_paper=body.max_labels_per_paper,
    )
    await session.commit()
    return status


@router.post("/labelling/label-papers", response_model=LabelPapersResponse)
@_http_errors
async def label_papers(
    body: LabelPapersRequest,
    user: CurrentUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LabelPapersResponse:
    """The labelling backfill (design §6.5c): covers every library paper whose labelling is not
    current. ``estimate_only=true`` returns the paper count and the cost estimate;
    ``estimate_only=false`` enqueues one ``reprocess`` queue item per paper restricted to the
    ``label`` sub-step (``queue_items.analysis_substeps = [label]``) and returns the number
    enqueued."""
    response = await service.label_papers(
        session, estimate_only=body.estimate_only, user_id=user.id
    )
    if not body.estimate_only:
        await session.commit()
    return response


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
    The body either references an existing ``label_id`` or creates a new label from ``name``.
    404 for an unknown paper/label, 409 when the name is taken or the paper already carries the
    label."""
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
