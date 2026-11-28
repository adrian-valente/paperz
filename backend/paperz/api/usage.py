"""Admin: LLM usage and cost by task, model and day (design §12).

Placeholder pre-registered by T13 (planning/2026-11-28-sprint-2.md): T19 adds the schemas and
route stubs, T22 implements them. Do not register routers anywhere else.

``GET /admin/usage?group_by=task|model|day&from=&to=`` aggregates ``llm_usage`` (calls, tokens,
cost; cost from LiteLLM's price table or ``llm.prices``). The route requires ``AdminUser``.
T19 stub style (as in T8a): fixed, schema-valid example buckets, no database; T22 replaces the
body with the aggregation query.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query

from paperz.auth.deps import AdminUser
from paperz.schemas.admin import UsageBucket, UsageGroupBy, UsageResponse, UsageTotals

router = APIRouter(tags=["admin"])

_STUB_DAY = datetime(2026, 11, 28, 0, 0, 0, tzinfo=UTC)


def _example_usage(group_by: UsageGroupBy) -> UsageResponse:
    if group_by is UsageGroupBy.MODEL:
        buckets = [
            UsageBucket(
                key="mistral/mistral-large-4",
                calls=41,
                input_tokens=812_400,
                output_tokens=96_200,
                cost_usd=1.13,
            ),
            UsageBucket(
                key="mistral/mistral-embed",
                calls=69,
                input_tokens=231_000,
                output_tokens=0,
                cost_usd=0.02,
            ),
        ]
    elif group_by is UsageGroupBy.DAY:
        buckets = [
            UsageBucket(
                key="2026-11-27",
                calls=22,
                input_tokens=402_100,
                output_tokens=51_300,
                cost_usd=0.60,
            ),
            UsageBucket(
                key="2026-11-28",
                calls=88,
                input_tokens=641_300,
                output_tokens=44_900,
                cost_usd=0.55,
            ),
        ]
    else:
        buckets = [
            UsageBucket(
                key="classify_type",
                calls=12,
                input_tokens=96_000,
                output_tokens=3_100,
                cost_usd=0.08,
            ),
            UsageBucket(
                key="summarize",
                calls=12,
                input_tokens=510_000,
                output_tokens=61_000,
                cost_usd=0.79,
            ),
            UsageBucket(
                key="classify_citations",
                calls=9,
                input_tokens=88_400,
                output_tokens=18_200,
                cost_usd=0.10,
            ),
            UsageBucket(
                key="extract_artifacts",
                calls=12,
                input_tokens=41_200,
                output_tokens=6_400,
                cost_usd=0.04,
            ),
            UsageBucket(
                key="embed",
                calls=65,
                input_tokens=76_800,
                output_tokens=0,
                cost_usd=0.01,
            ),
        ]
    return UsageResponse(
        group_by=group_by,
        from_=_STUB_DAY,
        to=None,
        buckets=buckets,
        totals=UsageTotals(
            calls=sum(b.calls for b in buckets),
            input_tokens=sum(b.input_tokens for b in buckets),
            output_tokens=sum(b.output_tokens for b in buckets),
            cost_usd=round(sum(b.cost_usd or 0.0 for b in buckets), 4),
        ),
    )


@router.get("/admin/usage", response_model=UsageResponse)
async def get_usage(
    user: AdminUser,
    group_by: Annotated[UsageGroupBy, Query()] = UsageGroupBy.TASK,
    from_: Annotated[
        datetime | None, Query(alias="from", description="Inclusive lower bound on created_at.")
    ] = None,
    to: Annotated[
        datetime | None, Query(description="Exclusive upper bound on created_at.")
    ] = None,
) -> UsageResponse:
    """LLM usage aggregated by ``group_by`` (``task`` | ``model`` | ``day``), optionally bounded
    by ``from``/``to``. T22 runs the aggregation over ``llm_usage``; the T19 stub returns fixed
    example buckets for the requested grouping."""
    return _example_usage(group_by)
