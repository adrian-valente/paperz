"""Admin: LLM usage and cost by task, model and day (design §12).

Registered by T13; schemas and route stubs by T19; implemented by T22 (aggregation in
:mod:`paperz.admin.usage`). Do not register routers anywhere else.

``GET /admin/usage?group_by=task|model|day&from=&to=`` aggregates ``llm_usage`` (calls, tokens,
cost; a bucket's ``cost_usd`` is ``null`` when all its rows have no known price). The route
requires ``AdminUser``.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.usage import aggregate_usage
from paperz.auth.deps import AdminUser
from paperz.core.db import get_session
from paperz.schemas.admin import UsageGroupBy, UsageResponse

router = APIRouter(tags=["admin"])


@router.get("/admin/usage", response_model=UsageResponse)
async def get_usage(
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    group_by: Annotated[UsageGroupBy, Query()] = UsageGroupBy.TASK,
    from_: Annotated[
        datetime | None, Query(alias="from", description="Inclusive lower bound on created_at.")
    ] = None,
    to: Annotated[
        datetime | None, Query(description="Exclusive upper bound on created_at.")
    ] = None,
) -> UsageResponse:
    """LLM usage aggregated by ``group_by`` (``task`` | ``model`` | ``day``, UTC calendar days),
    optionally bounded by ``from``/``to`` on ``llm_usage.created_at``."""
    return await aggregate_usage(session, group_by, from_, to)
