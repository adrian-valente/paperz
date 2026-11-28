"""Admin: prompt templates, versioned (design §12).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

Versioning contract: like taxonomies, ``PUT /admin/prompts/{task}`` creates ``version + 1`` of
the task's template (activating it) and marks outputs produced with older versions stale;
``POST .../activate`` re-activates an older version. All routes require ``AdminUser``.

T19 stub style (as in T8a): the handlers return fixed, schema-valid examples (one active
template per chat task, plus a version history) and never touch the database, so the admin UI
(T25) can be built against the contract now. T22 replaces the bodies; paths, models and status
codes are the contract. The ``embed`` task has no prompt template (it is not a chat call), so
the stub 404s on it.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException
from fastapi import status as http_status

from paperz.auth.deps import AdminUser
from paperz.contracts.domain import LlmTask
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

_STUB_T0 = datetime(2026, 11, 28, 9, 0, 0, tzinfo=UTC)
_STUB_T1 = datetime(2026, 11, 28, 9, 5, 0, tzinfo=UTC)

_SYSTEM = (
    "You analyze research papers for a paper library. Answer only with the requested JSON "
    'schema; do not invent fields the paper does not support (use null / "not reported").'
)

_USER_EXAMPLES: dict[LlmTask, str] = {
    LlmTask.CLASSIFY_TYPE: (
        "Classify this paper into exactly one primary type and optional secondary types from the "
        "taxonomy below.\n\nTaxonomy:\n"
        "{% for t in paper_types %}- {{ t.key }}: {{ t.description }}\n{% endfor %}\n"
        "Paper:\nTitle: {{ title }}\nAbstract: {{ abstract }}\n..."
    ),
    LlmTask.SUMMARIZE: (
        "Write a structured summary of this paper following the schema of its primary type "
        "{{ type_key }}.\n\nSchema: {{ summary_schema }}\n\nFull text:\n{{ full_text }}"
    ),
    LlmTask.SUMMARIZE_SECTION_NOTES: (
        "Summarize these sections of a {{ type_key }} paper into notes that a final summary pass "
        "can use.\n\nSections:\n{{ sections }}"
    ),
    LlmTask.CLASSIFY_CITATIONS: (
        "For each citation edge below, decide why B cites A from the citation-type taxonomy.\n\n"
        "Taxonomy:\n{% for t in citation_types %}- {{ t.key }}: {{ t.description }}\n{% endfor %}\n"
        "Edges (B's context sentences, A's metadata):\n{{ edges }}"
    ),
    LlmTask.EXTRACT_ARTIFACTS: (
        "Classify each candidate link below as dataset, code, supplementary or irrelevant for this "
        "paper (a cited tool's repository is not this paper's code).\n\n"
        "Candidates:\n{{ candidates }}"
    ),
}


def _template_out(task: LlmTask, version: int, *, active: bool) -> PromptTemplateOut:
    return PromptTemplateOut(
        task=task,
        version=version,
        system=_SYSTEM,
        user=_USER_EXAMPLES[task],
        active=active,
        created_at=_STUB_T0 if version == 1 else _STUB_T1,
    )


def _require_task(task: LlmTask) -> None:
    if task not in PROMPTED_TASKS:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"no prompt template for task {task.value}",
        )


@router.get("/admin/prompts", response_model=PromptTemplateListResponse)
async def list_prompts(user: AdminUser) -> PromptTemplateListResponse:
    """The active template of every task that has one. T22 reads ``prompt_templates`` where
    ``active``; T19 stub returns one active version per chat task."""
    return PromptTemplateListResponse(
        items=[_template_out(task, 1, active=True) for task in PROMPTED_TASKS]
    )


@router.get("/admin/prompts/{task}/versions", response_model=PromptVersionListResponse)
async def list_prompt_versions(task: LlmTask, user: AdminUser) -> PromptVersionListResponse:
    """All versions of one task's template, newest first. T19 stub returns versions 2 (active)
    and 1."""
    _require_task(task)
    return PromptVersionListResponse(
        items=[_template_out(task, 2, active=True), _template_out(task, 1, active=False)]
    )


@router.put("/admin/prompts/{task}", response_model=PromptTemplateOut)
async def put_prompt(
    task: LlmTask,
    body: PromptTemplateUpdate,
    user: AdminUser,
) -> PromptTemplateOut:
    """Create ``version + 1`` of the task's template from ``body``, make it active, and mark
    outputs produced with older versions stale. T22 implements it; the T19 stub echoes the
    submitted templates at ``version + 1``."""
    _require_task(task)
    return PromptTemplateOut(
        task=task,
        version=2,
        system=body.system,
        user=body.user,
        active=True,
        created_at=_STUB_T1,
    )


@router.post("/admin/prompts/{task}/activate", response_model=PromptTemplateOut)
async def activate_prompt(
    task: LlmTask,
    body: ActivateVersionRequest,
    user: AdminUser,
) -> PromptTemplateOut:
    """Make ``body.version`` the active version of the task's template. T22 implements it; the
    T19 stub echoes the example at the requested version."""
    _require_task(task)
    return _template_out(task, body.version, active=True)
