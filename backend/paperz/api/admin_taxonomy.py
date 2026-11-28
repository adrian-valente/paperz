"""Admin: paper types and citation types, versioned (design §4.3, §4.4, §9.1).

Registered by T13; schemas and route stubs by T19; implemented by T22 (versioning in
:mod:`paperz.admin.taxonomy`). Do not register routers anywhere else.

Versioning contract: taxonomies are never edited in place — ``PUT`` creates ``version + 1`` of
the key (version 1 when the key is new), copying the fields the request leaves unspecified from
the previously active row, activates it in the same transaction, and re-marks dependent outputs
stale; ``POST .../activate`` makes one existing version the active one (e.g. a rollback), also
re-marking stale outputs. All routes require ``AdminUser``; mutations commit in the route.
404 for unknown keys / versions.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import taxonomy as taxonomy_service
from paperz.auth.deps import AdminUser
from paperz.core.db import get_session
from paperz.models.analysis import CitationType, PaperType
from paperz.schemas.admin import (
    ActivateVersionRequest,
    CitationTypeListResponse,
    CitationTypeOut,
    CitationTypeUpdate,
    PaperTypeListResponse,
    PaperTypeOut,
    PaperTypeUpdate,
)

router = APIRouter(tags=["admin"])


def _paper_type_out(row: PaperType) -> PaperTypeOut:
    return PaperTypeOut(
        id=row.id,
        key=row.key,
        name=row.name,
        description=row.description,
        summary_schema=row.summary_schema or {},
        summary_instructions=row.summary_instructions,
        secondary_fields=list(row.secondary_fields or []),
        active=row.active,
        version=row.version,
        created_at=row.created_at,
    )


def _citation_type_out(row: CitationType) -> CitationTypeOut:
    return CitationTypeOut(
        id=row.id,
        key=row.key,
        name=row.name,
        description=row.description,
        prompt_hint=row.prompt_hint,
        active=row.active,
        version=row.version,
        created_at=row.created_at,
    )


@router.get("/admin/taxonomy/paper-types", response_model=PaperTypeListResponse)
async def list_paper_types(
    user: AdminUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> PaperTypeListResponse:
    """The active version of every paper type, ordered by key."""
    rows = await taxonomy_service.list_paper_types(session)
    return PaperTypeListResponse(items=[_paper_type_out(row) for row in rows])


@router.put("/admin/taxonomy/paper-types/{key}", response_model=PaperTypeOut)
async def put_paper_type(
    key: str,
    body: PaperTypeUpdate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperTypeOut:
    """Create ``version + 1`` of the paper type (version 1 when the key is new), copying the
    previous version's fields and applying the body's changes, activate it, and mark dependent
    outputs stale. Returns the new version."""
    row = await taxonomy_service.upsert_paper_type(session, key, body)
    await session.commit()
    return _paper_type_out(row)


@router.post("/admin/taxonomy/paper-types/{key}/activate", response_model=PaperTypeOut)
async def activate_paper_type(
    key: str,
    body: ActivateVersionRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PaperTypeOut:
    """Make ``body.version`` the active version of the paper type (all other versions of the key
    become inactive) and re-mark dependent outputs stale. 404 when the key/version is unknown."""
    try:
        row = await taxonomy_service.activate_paper_type(session, key, body.version)
    except taxonomy_service.UnknownKey:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"no paper type {key} version {body.version}",
        ) from None
    await session.commit()
    return _paper_type_out(row)


@router.get("/admin/taxonomy/citation-types", response_model=CitationTypeListResponse)
async def list_citation_types(
    user: AdminUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> CitationTypeListResponse:
    """The active version of every citation type, ordered by key."""
    rows = await taxonomy_service.list_citation_types(session)
    return CitationTypeListResponse(items=[_citation_type_out(row) for row in rows])


@router.put("/admin/taxonomy/citation-types/{key}", response_model=CitationTypeOut)
async def put_citation_type(
    key: str,
    body: CitationTypeUpdate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CitationTypeOut:
    """Create ``version + 1`` of the citation type (version 1 when the key is new), activate it,
    and mark dependent citation classifications stale."""
    row = await taxonomy_service.upsert_citation_type(session, key, body)
    await session.commit()
    return _citation_type_out(row)


@router.post("/admin/taxonomy/citation-types/{key}/activate", response_model=CitationTypeOut)
async def activate_citation_type(
    key: str,
    body: ActivateVersionRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CitationTypeOut:
    """Make ``body.version`` the active version of the citation type. 404 when unknown."""
    try:
        row = await taxonomy_service.activate_citation_type(session, key, body.version)
    except taxonomy_service.UnknownKey:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"no citation type {key} version {body.version}",
        ) from None
    await session.commit()
    return _citation_type_out(row)
