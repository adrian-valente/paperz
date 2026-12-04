"""Shared PDF annotations (design §4.6, §9.3).

Contract stub filled in by T40 (planning/2026-12-04-sprint-4.md): the routes, their bodies and
their response models are the contract the frontend codes against; **T45 implements the CRUD,
permissions and events**. The stubs answer 501 with a clear detail, so a caller can tell "not
implemented" apart from "bad request" (422, e.g. a body that fails validation). Do not register
routers anywhere else."""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi import status as http_status

from paperz.auth.deps import CurrentUser
from paperz.schemas.annotations import (
    AnnotationCreate,
    AnnotationOut,
    AnnotationUpdate,
    PaperAnnotationsResponse,
)

router = APIRouter(tags=["annotations"])

_NOT_IMPLEMENTED = (
    "Annotations are a contract stub: T45 (sprint 4, planning/2026-12-04-sprint-4.md) implements "
    "these routes; the bodies and response models here are the contract."
)


@router.get("/papers/{paper_id}/annotations", response_model=PaperAnnotationsResponse)
async def list_paper_annotations(user: CurrentUser, paper_id: UUID) -> PaperAnnotationsResponse:
    """The paper's annotations, grouped into the current PDF's (drawn in the reader) and the
    replaced PDFs' (listed only). Visible to the whole team. Implemented by T45."""
    raise HTTPException(status_code=http_status.HTTP_501_NOT_IMPLEMENTED, detail=_NOT_IMPLEMENTED)


@router.post(
    "/papers/{paper_id}/annotations",
    response_model=AnnotationOut,
    status_code=http_status.HTTP_201_CREATED,
)
async def create_annotation(
    user: CurrentUser, paper_id: UUID, body: AnnotationCreate
) -> AnnotationOut:
    """Create a highlight (optionally with note and color) on one page of the paper's PDF; the
    caller becomes its author. Implemented by T45."""
    raise HTTPException(status_code=http_status.HTTP_501_NOT_IMPLEMENTED, detail=_NOT_IMPLEMENTED)


@router.patch("/annotations/{annotation_id}", response_model=AnnotationOut)
async def update_annotation(
    user: CurrentUser, annotation_id: UUID, body: AnnotationUpdate
) -> AnnotationOut:
    """Edit an annotation's note/color; only its author may (T45). An explicit ``null`` for
    ``note_md`` clears the note."""
    raise HTTPException(status_code=http_status.HTTP_501_NOT_IMPLEMENTED, detail=_NOT_IMPLEMENTED)


@router.delete("/annotations/{annotation_id}", status_code=http_status.HTTP_204_NO_CONTENT)
async def delete_annotation(user: CurrentUser, annotation_id: UUID) -> None:
    """Delete an annotation; its author or an admin may (T45)."""
    raise HTTPException(status_code=http_status.HTTP_501_NOT_IMPLEMENTED, detail=_NOT_IMPLEMENTED)
