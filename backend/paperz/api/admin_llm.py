"""Admin: model per LLM task and bulk reprocess with a cost estimate (design §6.7, §12).

Registered by T13; schemas and route stubs by T19; implemented by T22 (services in
:mod:`paperz.admin.models` and :mod:`paperz.admin.reprocess`). Do not register routers
anywhere else.

- ``GET /admin/models`` / ``PUT /admin/models/{task}`` read and write the ``llm.models``
  settings value (sprint-2 default: ``mistral/mistral-large-4`` for every chat task,
  ``mistral/mistral-embed`` for ``embed``), so models change without code changes. ``PUT``
  answers with a ``warning`` when LiteLLM has no price for the submitted model id (computed only
  when ``paperz.llm`` — T16 — is importable).
- ``POST /admin/reprocess/estimate`` returns the cost estimate shown before a bulk reprocess
  (papers x median cost per analyzed paper from ``llm_usage``, with a documented fallback
  constant before any data exists); ``POST /admin/reprocess`` enqueues the matching papers as
  ``reprocess`` queue items (priority 80), so the one-paper-at-a-time rule holds. Papers that
  already have an open queue item are skipped.

All routes require ``AdminUser``; mutations commit in the route.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models, get_llm_prices, model_price_warning, set_llm_model
from paperz.admin.reprocess import bulk_reprocess, estimate_reprocess
from paperz.auth.deps import AdminUser
from paperz.contracts.domain import LlmTask
from paperz.core.db import get_session
from paperz.schemas.admin import (
    BulkReprocessRequest,
    BulkReprocessResponse,
    LlmModelsOut,
    ModelOut,
    ModelUpdate,
    ReprocessEstimate,
)

router = APIRouter(tags=["admin"])


@router.get("/admin/models", response_model=LlmModelsOut)
async def get_models(
    user: AdminUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> LlmModelsOut:
    """The model per LLM task (the ``llm.models`` settings value merged over the sprint-2
    defaults)."""
    return LlmModelsOut(models=await get_llm_models(session))


@router.put("/admin/models/{task}", response_model=ModelOut)
async def put_model(
    task: LlmTask,
    body: ModelUpdate,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ModelOut:
    """Set the model for one task (any LiteLLM model id string is accepted; stored in the
    ``llm.models`` settings value). Outputs produced with the old model are not automatically
    stale. The response carries a ``warning`` when LiteLLM's price table has no entry for the
    model (and ``llm.prices`` does not set one)."""
    await set_llm_model(session, task, body.model)
    warning = model_price_warning(body.model, llm_prices=await get_llm_prices(session))
    await session.commit()
    return ModelOut(task=task, model=body.model, warning=warning)


@router.post("/admin/reprocess/estimate", response_model=ReprocessEstimate)
async def estimate_reprocess_route(
    body: BulkReprocessRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReprocessEstimate:
    """The cost estimate for a bulk reprocess of ``body.filter`` papers, shown in the admin UI
    before confirming (design §6.7): papers x median cost per analyzed paper from ``llm_usage``,
    or the documented fallback constant when no cost data exists yet (``basis`` says which).
    With ``steps = ["analyze"]`` the count includes ``needs_pdf`` papers (the U2 abstract-basis
    backfill), like the bulk route below."""
    papers, cost, basis = await estimate_reprocess(session, body.filter, steps=body.steps)
    return ReprocessEstimate(papers=papers, estimated_cost_usd=cost, basis=basis)


@router.post("/admin/reprocess", response_model=BulkReprocessResponse)
async def reprocess_bulk(
    body: BulkReprocessRequest,
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BulkReprocessResponse:
    """Enqueue every paper matching ``body.filter`` (``stale`` / ``never_analyzed`` / ``all``) as
    a ``reprocess`` queue item (priority 80, ``steps`` subset), so the one-paper-at-a-time rule
    holds (design §6.7). Papers that already have an open queue item are skipped. By default
    only papers with a PDF are covered; with ``steps = ["analyze"]`` the parked ``needs_pdf``
    papers are included too (the U2 abstract-basis type backfill)."""
    enqueued = await bulk_reprocess(
        session, filter_=body.filter, steps=body.steps, enqueued_by=user.id
    )
    await session.commit()
    return BulkReprocessResponse(enqueued=enqueued, filter=body.filter)
