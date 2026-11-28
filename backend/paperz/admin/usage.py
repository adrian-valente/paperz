"""LLM usage aggregation and cost statistics (design §12; T22).

``GET /admin/usage`` aggregates ``llm_usage`` by task, model or UTC day (calls, tokens, cost;
``cost_usd`` is ``NULL`` when the model has no known price, and a bucket's cost is ``NULL`` when
all its rows are). The queue overview's ``estimated_cost_usd`` (design §6.7) and the bulk
reprocess estimate use the per-paper cost statistics here.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PdfStatus, QueueItemKind, QueueItemState
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.schemas.admin import UsageBucket, UsageGroupBy, UsageResponse, UsageTotals


async def aggregate_usage(
    session: AsyncSession,
    group_by: UsageGroupBy,
    from_: datetime | None,
    to: datetime | None,
) -> UsageResponse:
    """Aggregate ``llm_usage`` into buckets by ``group_by`` (task | model | day), optionally
    bounded by ``from_`` (inclusive) / ``to`` (exclusive) on ``created_at``. Day buckets are UTC
    calendar days (``YYYY-MM-DD``)."""
    key_expr: Any = {
        UsageGroupBy.TASK: LlmUsage.task,
        UsageGroupBy.MODEL: LlmUsage.model,
        UsageGroupBy.DAY: func.to_char(func.timezone("UTC", LlmUsage.created_at), "YYYY-MM-DD"),
    }[group_by]
    stmt: Select[tuple[Any, ...]] = select(
        key_expr.label("key"),
        func.count().label("calls"),
        func.sum(LlmUsage.input_tokens).label("input_tokens"),
        func.sum(LlmUsage.output_tokens).label("output_tokens"),
        func.sum(LlmUsage.cost_usd).label("cost_usd"),
    ).group_by(key_expr)
    if from_ is not None:
        stmt = stmt.where(LlmUsage.created_at >= from_)
    if to is not None:
        stmt = stmt.where(LlmUsage.created_at < to)
    stmt = stmt.order_by(key_expr)
    rows = (await session.execute(stmt)).all()
    buckets = [
        UsageBucket(
            key=str(row.key),
            calls=int(row.calls),
            input_tokens=int(row.input_tokens or 0),
            output_tokens=int(row.output_tokens or 0),
            cost_usd=float(row.cost_usd) if row.cost_usd is not None else None,
        )
        for row in rows
    ]
    totals_cost = (
        float(sum(b.cost_usd for b in buckets if b.cost_usd is not None))
        if any(b.cost_usd is not None for b in buckets)
        else None
    )
    return UsageResponse(
        group_by=group_by,
        from_=from_,
        to=to,
        buckets=buckets,
        totals=UsageTotals(
            calls=sum(b.calls for b in buckets),
            input_tokens=sum(b.input_tokens for b in buckets),
            output_tokens=sum(b.output_tokens for b in buckets),
            cost_usd=totals_cost,
        ),
    )


async def get_observed_oa_rate(session: AsyncSession) -> float:
    """The observed open-access rate: among papers whose PDF search ran (``pdf_status`` in
    ``found`` / ``uploaded`` / ``not_found``), the share that ended with a PDF. Fallback ``1.0``
    before any paper reached that point (documented assumption: with no data, assume OA)."""
    rows = (
        await session.execute(select(Paper.pdf_status, func.count()).group_by(Paper.pdf_status))
    ).all()
    total = 0
    with_pdf = 0
    for pdf_status, count in rows:
        if pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED, PdfStatus.NOT_FOUND):
            total += int(count)
            if pdf_status in (PdfStatus.FOUND, PdfStatus.UPLOADED):
                with_pdf += int(count)
    if total == 0:
        return 1.0
    return with_pdf / total


async def queue_estimated_cost_usd(session: AsyncSession) -> float | None:
    """The queue overview's ``estimated_cost_usd`` (design §6.7 "estimated remaining LLM cost"):
    pending (``queued``) ``process`` / ``reprocess`` items x observed OA rate x median cost per
    analyzed paper from ``llm_usage`` (see
    :func:`paperz.admin.reprocess.median_cost_per_analyzed_paper`). Shown only, never blocks.

    ``None`` when no per-paper cost data exists yet."""
    from paperz.admin.reprocess import median_cost_per_analyzed_paper

    pending = (
        await session.execute(
            select(func.count())
            .select_from(QueueItem)
            .where(
                QueueItem.state == QueueItemState.QUEUED,
                QueueItem.kind.in_([QueueItemKind.PROCESS, QueueItemKind.REPROCESS]),
            )
        )
    ).scalar_one()
    median, n = await median_cost_per_analyzed_paper(session)
    if n == 0 or median is None:
        return None
    oa_rate = await get_observed_oa_rate(session)
    return float(pending) * oa_rate * median


__all__ = [
    "aggregate_usage",
    "get_observed_oa_rate",
    "queue_estimated_cost_usd",
]
