"""Admin: LLM usage and cost by task, model and day (design §12), and the usage of the external
metadata APIs (sprint 5 follow-up S2).

Registered by T13; schemas and route stubs by T19; implemented by T22 (aggregation in
:mod:`paperz.admin.usage`). Do not register routers anywhere else.

``GET /admin/usage?group_by=task|model|day&from=&to=`` aggregates ``llm_usage`` (calls, tokens,
cost; a bucket's ``cost_usd`` is ``null`` when all its rows have no known price).
``GET /usage/sources?from=&to=&group=source|day`` aggregates ``source_usage_daily`` (requests,
cache hits, errors, rate limits and mean latency per source or per day; aggregation in
:mod:`paperz.admin.source_usage`). Both routes require ``AdminUser``.
"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.source_usage import aggregate_source_usage
from paperz.admin.usage import aggregate_usage
from paperz.auth.deps import AdminUser
from paperz.core.db import get_session
from paperz.schemas.admin import UsageGroupBy, UsageResponse
from paperz.schemas.usage import SourceUsageGroup, SourceUsageResponse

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


@router.get("/usage/sources", response_model=SourceUsageResponse)
async def get_source_usage(
    user: AdminUser,
    session: Annotated[AsyncSession, Depends(get_session)],
    group: Annotated[SourceUsageGroup, Query()] = SourceUsageGroup.SOURCE,
    from_: Annotated[
        date | None, Query(alias="from", description="Inclusive first UTC day (YYYY-MM-DD).")
    ] = None,
    to: Annotated[date | None, Query(description="Exclusive last UTC day (YYYY-MM-DD).")] = None,
) -> SourceUsageResponse:
    """Usage of the external metadata APIs (Semantic Scholar, Crossref, arXiv, bioRxiv, PubMed,
    Unpaywall) on the UTC days ``[from, to)``: per source (``group=source``, with each source's
    days and breaker state) or per day (``group=day``), plus the totals. 422 when ``to`` is not
    after ``from``."""
    if from_ is not None and to is not None and to <= from_:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="'to' must be after 'from' (it is exclusive)",
        )
    return await aggregate_source_usage(session, group, from_, to)
