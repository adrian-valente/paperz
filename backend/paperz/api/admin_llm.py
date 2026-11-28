"""Admin: model per LLM task and bulk reprocess with a cost estimate (design §6.7, §12).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

- ``GET /admin/models`` / ``PUT /admin/models/{task}`` read and write the ``llm.models``
  settings value (sprint-2 default: ``mistral/mistral-large-4`` for every chat task,
  ``mistral/mistral-embed`` for ``embed``), so models change without code changes.
- ``POST /admin/reprocess/estimate`` returns the cost estimate shown before a bulk reprocess
  (pending papers x observed median cost per analyzed paper from ``llm_usage``, with a fallback
  constant before any data exists); ``POST /admin/reprocess`` enqueues the matching papers as
  ``reprocess`` queue items (priority 80), so the one-paper-at-a-time rule holds.

All routes require ``AdminUser``. T19 stub style (as in T8a): fixed, schema-valid examples,
no database; T22 replaces the bodies.
"""

from fastapi import APIRouter

from paperz.auth.deps import AdminUser
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL
from paperz.schemas.admin import (
    BulkReprocessRequest,
    BulkReprocessResponse,
    LlmModelsOut,
    ModelOut,
    ModelUpdate,
    ReprocessEstimate,
)

router = APIRouter(tags=["admin"])


def _example_models() -> dict[LlmTask, str]:
    return {
        LlmTask.CLASSIFY_TYPE: DEFAULT_LLM_MODEL,
        LlmTask.SUMMARIZE: DEFAULT_LLM_MODEL,
        LlmTask.SUMMARIZE_SECTION_NOTES: DEFAULT_LLM_MODEL,
        LlmTask.CLASSIFY_CITATIONS: DEFAULT_LLM_MODEL,
        LlmTask.EXTRACT_ARTIFACTS: DEFAULT_LLM_MODEL,
        LlmTask.EMBED: DEFAULT_EMBED_MODEL,
    }


@router.get("/admin/models", response_model=LlmModelsOut)
async def get_models(user: AdminUser) -> LlmModelsOut:
    """The model per LLM task (``llm.models``). T19 stub returns the sprint-2 defaults."""
    return LlmModelsOut(models=_example_models())


@router.put("/admin/models/{task}", response_model=ModelOut)
async def put_model(task: LlmTask, body: ModelUpdate, user: AdminUser) -> ModelOut:
    """Set the model for one task (stored in the ``llm.models`` settings value; outputs produced
    with the old model are not automatically stale). T19 stub echoes the submitted model."""
    return ModelOut(task=task, model=body.model)


@router.post("/admin/reprocess/estimate", response_model=ReprocessEstimate)
async def estimate_reprocess(
    body: BulkReprocessRequest,
    user: AdminUser,
) -> ReprocessEstimate:
    """The cost estimate for a bulk reprocess of ``body.filter`` papers, shown in the admin UI
    before confirming (design §6.7). T22 computes ``papers x median cost per analyzed paper``
    from ``llm_usage`` (fallback constant before any data exists). T19 stub returns a fixed
    example."""
    return ReprocessEstimate(
        papers=12,
        estimated_cost_usd=0.84,
        basis="12 papers x 0.07 USD median cost per analyzed paper "
        "(n=34 analyzed papers in llm_usage)",
    )


@router.post("/admin/reprocess", response_model=BulkReprocessResponse)
async def reprocess_bulk(
    body: BulkReprocessRequest,
    user: AdminUser,
) -> BulkReprocessResponse:
    """Enqueue every paper matching ``body.filter`` (``stale`` / ``never_analyzed`` / ``all``)
    as a ``reprocess`` queue item (priority 80, ``steps`` subset). T19 stub returns a fixed
    example count."""
    return BulkReprocessResponse(enqueued=12, filter=body.filter)
