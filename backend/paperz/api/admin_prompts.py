"""Admin: prompt templates, versioned (design §12).

Registered by T13; schemas and route stubs by T19; implemented by T22 (versioning in
:mod:`paperz.admin.taxonomy`). Do not register routers anywhere else.

Versioning contract: like taxonomies, ``PUT /admin/prompts/{task}`` creates ``version + 1`` of
the task's template (version 1 when the task has none), activates it, and marks outputs produced
with older versions stale; ``POST .../activate`` re-activates an older version. All routes
require ``AdminUser``; mutations commit in the route. The ``embed`` task has no prompt template
(it is not a chat call), so its routes 404.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi import status as http_status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin import taxonomy as taxonomy_service
from paperz.auth.deps import AdminUser
from paperz.contracts.domain import LlmTask
from paperz.core.db import get_session
from paperz.models.llm import PromptTemplate
from paperz.schemas.admin import (
    ActivateVersionRequest,
    PromptTemplateListResponse,
    PromptTemplateOut,
    PromptTemplateUpdate,
    PromptVersionListResponse,
)

router = APIRouter(tags=["admin"])

#: Tasks that render a prompt (``prompt_templates`` rows). ``embed`` is not a chat call.
PROMPTED_TASKS: tuple[LlmTask, ...] = (
    LlmTask.CLASSIFY_TYPE,
    LlmTask.SUMMARIZE,
    LlmTask.SUMMARIZE_SECTION_NOTES,
    LlmTask.CLASSIFY_CITATIONS,
    LlmTask.EXTRACT_ARTIFACTS,
)


def _template_out(row: PromptTemplate) -> PromptTemplateOut:
    return PromptTemplateOut(
        task=row.task,
        version=row.version,
        system=row.system,
        user=row.user,
        active=row.active,
        created_at=row.created_at,
    )


def _require_task(task: LlmTask) -> None:
    if task not in PROMPTED_TASKS:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"no prompt template for task {task.value}",
        )


@router.get("/admin/prompts", response_model=PromptTemplateListResponse)
async def list_prompts(
    user: AdminUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> PromptTemplateListResponse:
    """The active template of every task that has one, ordered by task."""
    rows = await taxonomy_service.list_prompts(session)
    return PromptTemplateListResponse(items=[_template_out(row) for row in rows])


@router.get("/admin/prompts/{task}/versions", response_model=PromptVersionListResponse)
async def list_prompt_versions(
    task: LlmTask,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PromptVersionListResponse:
    """All versions of one task's template, newest first. 404 for a task without templates
    (``embed``)."""
    _require_task(task)
    rows = await taxonomy_service.list_prompt_versions(session, task)
    return PromptVersionListResponse(items=[_template_out(row) for row in rows])


@router.put("/admin/prompts/{task}", response_model=PromptTemplateOut)
async def put_prompt(
    task: LlmTask,
    body: PromptTemplateUpdate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PromptTemplateOut:
    """Create ``version + 1`` of the task's template from ``body``, make it active, and mark
    outputs produced with older versions stale. 404 for ``embed``."""
    _require_task(task)
    row = await taxonomy_service.upsert_prompt(session, task, body.system, body.user, by=user.id)
    await session.commit()
    return _template_out(row)


@router.post("/admin/prompts/{task}/activate", response_model=PromptTemplateOut)
async def activate_prompt(
    task: LlmTask,
    body: ActivateVersionRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PromptTemplateOut:
    """Make ``body.version`` the active version of the task's template and re-mark stale
    outputs. 404 for ``embed`` or an unknown version."""
    _require_task(task)
    try:
        row = await taxonomy_service.activate_prompt(session, task, body.version)
    except taxonomy_service.UnknownKey:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"no prompt template for task {task.value} version {body.version}",
        ) from None
    await session.commit()
    return _template_out(row)
