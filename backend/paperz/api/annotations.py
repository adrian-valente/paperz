"""Shared PDF annotations (design §4.6, §9.3).

Implemented by T45 (planning/2026-12-04-sprint-4.md) on top of :mod:`paperz.annotations.service`;
the route signatures, bodies and response models are T40's contract, the frontend codes against
them. Every handler requires auth (``CurrentUser``); reads are team-visible, only the author
edits an annotation (403), the author or an admin deletes it (403). Mutations commit in the route,
so the ``paperz_events`` NOTIFY payloads of the published
:class:`~paperz.contracts.events.AnnotationChanged` events are delivered on commit. Do not
register routers anywhere else."""

import functools
from collections.abc import Awaitable, Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.annotations import service
from paperz.annotations.service import AnnotationsError
from paperz.auth.deps import CurrentUser
from paperz.core.db import get_session
from paperz.queue.events import PgEventPublisher
from paperz.schemas.annotations import (
    AnnotationCreate,
    AnnotationOut,
    AnnotationUpdate,
    PaperAnnotationsResponse,
)

router = APIRouter(tags=["annotations"])


def _http_errors[**P, R](func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
    """Translate the service's :class:`AnnotationsError` into the documented HTTP answer."""

    @functools.wraps(func)
    async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return await func(*args, **kwargs)
        except AnnotationsError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None

    return wrapper


@router.get("/papers/{paper_id}/annotations", response_model=PaperAnnotationsResponse)
@_http_errors
async def list_paper_annotations(
    user: CurrentUser,
    paper_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperAnnotationsResponse:
    """The paper's annotations, grouped into the current PDF's (drawn in the reader) and the
    replaced PDFs' (listed only). Visible to the whole team; sorted by page, then the top of the
    first rect, then creation time. 404 for an unknown paper."""
    return await service.list_annotations(session, paper_id, user)


@router.post(
    "/papers/{paper_id}/annotations",
    response_model=AnnotationOut,
    status_code=http_status.HTTP_201_CREATED,
)
@_http_errors
async def create_annotation(
    user: CurrentUser,
    paper_id: UUID,
    body: AnnotationCreate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AnnotationOut:
    """Create a highlight (optionally with note and color) on one page of the paper's PDF; the
    caller becomes its author. 404 for an unknown paper, 422 when ``artifact_id`` is not a stored
    PDF of this paper or ``page`` is beyond the known page count. Publishes ``annotation.changed``
    (``created``) on commit."""
    out = await service.create_annotation(
        session, paper_id, body, user, publish=PgEventPublisher(session)
    )
    await session.commit()
    return out


@router.patch("/annotations/{annotation_id}", response_model=AnnotationOut)
@_http_errors
async def update_annotation(
    user: CurrentUser,
    annotation_id: UUID,
    body: AnnotationUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AnnotationOut:
    """Edit an annotation's note/color; only its author may (403 otherwise). An explicit
    ``null`` for ``note_md`` clears the note; rects/quote/page are immutable (delete and
    recreate). 404 for an unknown annotation. Publishes ``annotation.changed`` (``updated``) on
    commit."""
    out = await service.update_annotation(
        session, annotation_id, body, user, publish=PgEventPublisher(session)
    )
    await session.commit()
    return out


@router.delete("/annotations/{annotation_id}", status_code=http_status.HTTP_204_NO_CONTENT)
@_http_errors
async def delete_annotation(
    user: CurrentUser,
    annotation_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Delete an annotation; its author or an admin may (403 otherwise). 404 for an unknown
    annotation. Publishes ``annotation.changed`` (``deleted``) on commit."""
    await service.delete_annotation(session, annotation_id, user, publish=PgEventPublisher(session))
    await session.commit()
