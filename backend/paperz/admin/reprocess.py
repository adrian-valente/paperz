"""Bulk/single reprocess and its cost estimate (design §6.7, §11).

A reprocess goes through ``queue_items`` with ``kind = 'reprocess'`` and priority
:data:`~paperz.contracts.pipeline.Priority.MANUAL_REPROCESS` (80), so the one-paper-at-a-time
rule holds (design §6.7). ``start_step`` is the first requested step in pipeline order (``None``
= all steps, the ``DEFAULT_START_STEP`` of a reprocess item).

The frozen :class:`~paperz.contracts.pipeline.Enqueuer` protocol has no ``steps`` argument, so
:func:`enqueue_reprocess` sets the ``queue_items.steps`` column on the returned item id with a
raw ``UPDATE`` **in the same transaction** as the enqueue (the enqueue's own ``ON CONFLICT``
clause keeps an existing ``steps`` value via ``COALESCE``, so the explicit update is what makes
the requested subset authoritative). The same ``UPDATE`` sets
``queue_items.analysis_substeps`` (the ``ReprocessRequest.substeps`` passthrough and the labelling
backfill's ``[label]``), so both columns are authoritative.

Filters (``POST /admin/reprocess{,/estimate}``): by default all of them cover only papers
**with a PDF** (``pdf_status IN ('found', 'uploaded')``) — ``needs_pdf`` papers are never
reprocessed, because re-running e.g. ``pdf_search`` on them just parks them again. **Exception:**
when the requested ``steps`` are exactly ``[analyze]``, the filters also include
``needs_pdf`` papers: the ``analyze`` step classifies them from the title + abstract (the
abstract-basis backfill), and the runner keeps them parked. So a bulk reprocess with
``steps = ["analyze"]`` backfills the types of paywalled papers:

- ``stale``: papers with at least one stale analysis output (``paper_classifications.stale`` or
  ``summaries.stale``);
- ``never_analyzed``: papers with no ``llm`` classification row and no summary;
- ``all``: every **library** paper (with or without a PDF, when ``steps = ["analyze"]``).

All filters cover **library papers only** (``papers.in_library``, sprint 6 library model):
references are never bulk-reprocessed — nothing is ever enqueued for one.

The estimate is ``papers x median cost per analyzed paper`` from ``llm_usage`` (per-paper total
cost over all tasks that carry a ``paper_id``, embed included; cache hits count as their recorded
0). Before any data exists a documented fallback constant is used instead, and ``basis`` says
which of the two was used.
"""

from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.staleness import stale_paper_ids
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, PdfStatus, QueueItemKind
from paperz.contracts.pipeline import PIPELINE_ORDER, Priority, StepName
from paperz.library import library_predicate
from paperz.models.analysis import PaperClassification, Summary
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.queue.enqueue import PgEnqueuer
from paperz.queue.service import OPEN_STATES
from paperz.schemas.admin import ReprocessFilter

#: Fallback cost per analyzed paper when ``llm_usage`` has no per-paper cost yet — an
#: order-of-magnitude constant for one paper analyzed end-to-end on the default model
#: (mistral-large-4), used until the first real numbers exist. See the module docstring.
FALLBACK_COST_PER_ANALYZED_PAPER_USD = 0.10

#: A paper "has a PDF" when its ``pdf_status`` says so — by default ``needs_pdf`` papers are
#: excluded from every reprocess filter (see :func:`papers_for_filter`).
HAS_PDF = Paper.pdf_status.in_([PdfStatus.FOUND, PdfStatus.UPLOADED])


def _includes_needs_pdf(steps: list[StepName] | None) -> bool:
    """Whether a reprocess with this step subset may include ``needs_pdf`` papers. Only a
    reprocess whose steps are exactly ``[analyze]`` does: the ``analyze`` step classifies a
    parked paper from its abstract (and the runner keeps it parked), while any other step set
    (e.g. all steps, or ``[pdf_search]``) keeps the HAS_PDF restriction — re-running those on a
    ``needs_pdf`` paper would just park it again."""
    return normalize_steps(steps) == [StepName.ANALYZE]


def normalize_steps(steps: list[StepName] | None) -> list[StepName] | None:
    """``None`` or empty means "all steps"; otherwise the subset in pipeline order."""
    if not steps:
        return None
    return sorted(set(steps), key=PIPELINE_ORDER.index)


def start_step_of(steps: list[StepName] | None) -> StepName | None:
    """The first requested step in pipeline order (``None`` = the item's default start)."""
    normalized = normalize_steps(steps)
    return normalized[0] if normalized else None


async def papers_for_filter(
    session: AsyncSession, filter_: ReprocessFilter, *, steps: list[StepName] | None = None
) -> list[Paper]:
    """The **library** papers a bulk reprocess covers (see the module docstring for the
    filters).

    With ``steps`` exactly ``[analyze]`` the HAS_PDF restriction is dropped, so parked
    ``needs_pdf`` library papers are included and get their abstract-basis type
    classification."""
    stmt = select(Paper).where(await library_predicate(session))
    if not _includes_needs_pdf(steps):
        stmt = stmt.where(HAS_PDF)
    if filter_ is ReprocessFilter.ALL:
        pass
    elif filter_ is ReprocessFilter.STALE:
        stale_ids = await stale_paper_ids(session)
        if not stale_ids:
            return []
        stmt = stmt.where(Paper.id.in_(stale_ids))
    elif filter_ is ReprocessFilter.NEVER_ANALYZED:
        has_llm_classification = (
            select(1)
            .where(
                PaperClassification.paper_id == Paper.id,
                PaperClassification.source == ClassificationSource.LLM,
            )
            .exists()
        )
        has_summary = select(1).where(Summary.paper_id == Paper.id).exists()
        stmt = stmt.where(~has_llm_classification, ~has_summary)
    else:  # pragma: no cover - the enum is exhaustive
        raise ValueError(f"unknown reprocess filter: {filter_}")
    rows = (await session.execute(stmt.order_by(Paper.created_at, Paper.id))).scalars().all()
    return list(rows)


async def enqueue_reprocess(
    session: AsyncSession,
    *,
    paper_id: UUID,
    steps: list[StepName] | None,
    enqueued_by: UUID | None,
    substeps: list[AnalysisSubstepName] | None = None,
) -> UUID:
    """Enqueue one ``reprocess`` item (priority 80) for ``paper_id`` and return its id.

    The frozen ``Enqueuer`` protocol has no ``steps``/``substeps`` arguments, so the
    ``queue_items.steps`` and ``queue_items.analysis_substeps`` columns are set on the returned
    item id with a raw ``UPDATE`` in the same transaction (see the module docstring). ``None`` (or
    empty) means "all" for both and clears the column."""
    normalized = normalize_steps(steps)
    enqueuer = PgEnqueuer(session)
    item_id = await enqueuer(
        paper_id=paper_id,
        kind=QueueItemKind.REPROCESS,
        priority=Priority.MANUAL_REPROCESS,
        enqueued_by=enqueued_by,
        start_step=start_step_of(steps),
    )
    await session.execute(
        text(
            "UPDATE queue_items "
            "SET steps = CAST(:steps AS step_name[]), "
            "analysis_substeps = CAST(:substeps AS analysis_substep[]) "
            "WHERE id = :id"
        ),
        {
            "steps": [step.value for step in normalized] if normalized else None,
            "substeps": [substep.value for substep in substeps] if substeps else None,
            "id": item_id,
        },
    )
    return item_id


async def open_item_exists(session: AsyncSession, paper_id: UUID) -> bool:
    """Whether the paper already has a non-terminal queue item."""
    row = (
        await session.execute(
            select(QueueItem.id).where(
                QueueItem.paper_id == paper_id, QueueItem.state.in_(OPEN_STATES)
            )
        )
    ).first()
    return row is not None


async def bulk_reprocess(
    session: AsyncSession,
    *,
    filter_: ReprocessFilter,
    steps: list[StepName] | None,
    enqueued_by: UUID | None,
) -> int:
    """Enqueue every paper matching ``filter_`` as a ``reprocess`` item; returns how many were
    enqueued. Papers that already have an open queue item are skipped (re-claiming a running
    item with a different step subset would corrupt its run)."""
    enqueued = 0
    for paper in await papers_for_filter(session, filter_, steps=steps):
        if await open_item_exists(session, paper.id):
            continue
        await enqueue_reprocess(
            session,
            paper_id=paper.id,
            steps=steps,
            enqueued_by=enqueued_by,
        )
        enqueued += 1
    return enqueued


async def median_cost_per_analyzed_paper(session: AsyncSession) -> tuple[float | None, int]:
    """``(median cost per analyzed paper, number of analyzed papers)`` from ``llm_usage``:
    per-paper total cost (``SUM(cost_usd)`` grouped by ``paper_id``, over all tasks that carry a
    ``paper_id``, embed included; cache hits count as their recorded cost) — the median over
    those per-paper sums. ``(None, 0)`` when no per-paper cost data exists yet."""
    per_paper = (
        await session.execute(
            select(func.sum(LlmUsage.cost_usd).label("total"))
            .where(LlmUsage.paper_id.is_not(None), LlmUsage.cost_usd.is_not(None))
            .group_by(LlmUsage.paper_id)
        )
    ).all()
    totals = sorted(float(row.total) for row in per_paper if row.total is not None)
    if not totals:
        return None, 0
    n = len(totals)
    median = totals[n // 2] if n % 2 else (totals[n // 2 - 1] + totals[n // 2]) / 2
    return median, n


async def estimate_reprocess(
    session: AsyncSession, filter_: ReprocessFilter, *, steps: list[StepName] | None = None
) -> tuple[int, float, str]:
    """``(papers, estimated_cost_usd, basis)`` for the estimate endpoint: the number of papers
    the filter matches (with ``steps`` exactly ``[analyze]``, ``needs_pdf`` papers included)
    times the median cost per analyzed paper, or the documented fallback constant when no
    cost data exists yet."""
    papers = await papers_for_filter(session, filter_, steps=steps)
    median, n = await median_cost_per_analyzed_paper(session)
    if median is None:
        basis = (
            f"{len(papers)} papers x {FALLBACK_COST_PER_ANALYZED_PAPER_USD:.2f} USD fallback "
            "constant per paper (no analyzed papers in llm_usage yet)"
        )
        return len(papers), len(papers) * FALLBACK_COST_PER_ANALYZED_PAPER_USD, basis
    basis = (
        f"{len(papers)} papers x {median:.4f} USD median cost per analyzed paper "
        f"(n={n} analyzed papers in llm_usage)"
    )
    return len(papers), len(papers) * median, basis
