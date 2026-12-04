"""The embedding-coverage backfill (objective 5 of planning/2026-12-04-sprint-4.md; T44).

``POST /admin/search/embeddings`` counts the **library** papers (the ``scope=library`` predicate)
whose ``embed`` analysis output is missing or stale — the same currency rule the ``embed``
sub-step's ``is_current`` uses
(:func:`paperz.pipeline.steps.analyze.currency.analysis_output_staleness` with
``substeps=[embed]``), so the estimate and the enqueue can never disagree — and, with
``estimate_only=false``, enqueues one ``reprocess`` queue item per paper restricted to the
``embed`` sub-step (``queue_items.analysis_substeps = [embed]``, like T33's labelling backfill),
so a needs_pdf paper gets its abstract-basis embedding and a parsed paper a full-text re-embed.

The cost estimate prices the tokens the backfill will embed (title + abstract + latest tldr per
paper, plus the not-yet-embedded chunk texts) at the observed per-input-token price of ``embed``
calls in ``llm_usage`` when there is one, else at LiteLLM's bundled price for the embed model (via
:func:`paperz.llm.cost.cost_usd`). The LiteLLM import is lazy: the API process does not import
litellm at startup.
"""

from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models
from paperz.admin.reprocess import enqueue_reprocess
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask, PaperStatus, QueueItemState
from paperz.contracts.pipeline import StepName
from paperz.models.analysis import PaperSection
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.pipeline.steps.analyze.common import has_parsed_text, has_pdf
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
from paperz.search.scope import library_predicate

__all__ = [
    "enqueue_embedding_backfill",
    "estimate_embedding_backfill",
    "stale_embedding_papers",
]

#: Fallback when neither ``llm_usage`` nor LiteLLM knows a price: mistral-embed is cheap; the
#: bundled LiteLLM price map is used when it has the model, else this documented constant
#: (USD per input token) keeps the estimate in the right ballpark.
FALLBACK_EMBED_PRICE_PER_TOKEN = 0.02 / 1_000_000

#: Characters per token, the same estimate the fake LLM client and the analyze sub-steps use.
CHARS_PER_TOKEN = 4


async def _embed_can_run(session: AsyncSession, paper: Paper) -> bool:
    """Whether the analyze step would run the embed sub-step for ``paper``: from the parsed text
    when it has body sections, or from the abstract when there is neither text nor a PDF. A PDF
    that is not parsed (not yet, or the parse failed) or a parse without body sections makes the
    analyze step skip the paper, so a backfill reprocess would be a no-op re-enqueued on every
    run."""
    if await has_parsed_text(session, paper.id):
        sections = (
            await session.execute(
                select(func.count())
                .select_from(PaperSection)
                .where(PaperSection.paper_id == paper.id)
            )
        ).scalar_one()
        return sections > 0
    return not await has_pdf(session, paper)


async def stale_embedding_papers(session: AsyncSession) -> list[Paper]:
    """The library-scope papers whose paper embedding is missing or stale, or that have chunks
    without embeddings — decided by the shared currency rule (the EMBED entry of
    :func:`analysis_output_staleness`), so the estimate matches exactly what a reprocess of the
    ``embed`` sub-step would redo. Papers the embed sub-step cannot serve (see
    :func:`_embed_can_run`) are left out, and so are papers that never went through the pipeline
    (only ``ready`` and ``needs_pdf`` papers are covered): a reprocess item completing on a
    never-processed ``queued`` paper would give it a terminal status (``ready``) without it
    ever being resolved or searched for a PDF. Those papers are embedded when they are processed."""
    papers = (
        (
            await session.execute(
                select(Paper)
                .where(
                    await library_predicate(session),
                    Paper.status.in_((PaperStatus.READY, PaperStatus.NEEDS_PDF)),
                )
                .order_by(Paper.created_at, Paper.id)
            )
        )
        .scalars()
        .all()
    )
    out: list[Paper] = []
    for paper in papers:
        states = await analysis_output_staleness(
            session, paper.id, substeps=(AnalysisSubstepName.EMBED,)
        )
        if not states[0].current and await _embed_can_run(session, paper):
            out.append(paper)
    return out


async def _estimated_input_tokens(
    session: AsyncSession, paper_ids: list[UUID], embed_model: str
) -> int:
    """Approximate input tokens the backfill will embed: per paper title + abstract + latest
    summary tldr, plus the texts of its chunks that are not embedded with the current model
    (the embed sub-step sends them in one batched call per paper)."""
    if not paper_ids:
        return 0
    stmt = text(
        """
        SELECT COALESCE(SUM(
            (length(coalesce(p.title, '')) + length(coalesce(p.abstract, ''))
             + COALESCE((SELECT length(s.tldr) FROM summaries s
                         WHERE s.paper_id = p.id ORDER BY s.version DESC LIMIT 1), 0)
             + COALESCE((SELECT sum(length(c.text)) FROM chunks c
                         WHERE c.paper_id = p.id
                           AND (c.embedding IS NULL OR c.embedding_model <> :model)), 0)
            ) / :chars_per_token
        ), 0)
        FROM papers p WHERE p.id = ANY(:ids)
        """
    )
    row = await session.execute(
        stmt,
        {
            "ids": paper_ids,
            "model": embed_model,
            "chars_per_token": CHARS_PER_TOKEN,
        },
    )
    return int(row.scalar_one())


async def _price_per_input_token(session: AsyncSession, embed_model: str) -> tuple[float, str]:
    """``(USD per input token, basis)``: the observed average cost per input token of ``embed``
    calls in ``llm_usage`` when there is one, else LiteLLM's bundled price for ``embed_model``
    (via :func:`paperz.llm.cost.cost_usd` with one million input tokens), else the documented
    fallback constant."""
    row = (
        await session.execute(
            select(func.sum(LlmUsage.cost_usd), func.sum(LlmUsage.input_tokens)).where(
                LlmUsage.task == LlmTask.EMBED,
                LlmUsage.cost_usd.is_not(None),
                LlmUsage.input_tokens > 0,
            )
        )
    ).one()
    total_cost, total_tokens = row[0], row[1]
    if total_cost is not None and total_tokens:
        return float(total_cost) / float(total_tokens), (
            f"observed average cost per input token of {LlmTask.EMBED.value} calls in "
            f"llm_usage ({float(total_cost):.6f} USD over {int(total_tokens)} tokens)"
        )
    from paperz.llm.cost import cost_usd  # lazy: pulls in litellm

    per_mtok = cost_usd(
        model=embed_model,
        input_tokens=1_000_000,
        output_tokens=0,
        prices={},
        call_type="embedding",
    )
    if per_mtok is not None:
        return per_mtok / 1_000_000, (
            f"LiteLLM's bundled price for {embed_model} ({per_mtok:.6f} USD per M input tokens)"
        )
    return FALLBACK_EMBED_PRICE_PER_TOKEN, (
        f"fallback constant (no embed cost data in llm_usage and no LiteLLM price for "
        f"{embed_model})"
    )


async def estimate_embedding_backfill(
    session: AsyncSession, papers: list[Paper]
) -> tuple[int, float | None, str]:
    """``(estimated_input_tokens, estimated_cost_usd, basis)`` for embedding ``papers``: one
    ``embed`` sub-step run per paper (the paper vector call plus the chunk batch ride in the same
    run), priced per input token."""
    models = await get_llm_models(session)
    embed_model = models[LlmTask.EMBED]
    tokens = await _estimated_input_tokens(session, [p.id for p in papers], embed_model)
    price, price_basis = await _price_per_input_token(session, embed_model)
    basis = (
        f"{len(papers)} papers x 1 embed sub-step run each; ~{tokens} input tokens at "
        f"{price * 1_000_000:.6f} USD per M tokens ({price_basis})"
    )
    return tokens, tokens * price, basis


async def _queued_or_running_item_exists(session: AsyncSession, paper_id: UUID) -> bool:
    row = (
        await session.execute(
            select(QueueItem.id).where(
                QueueItem.paper_id == paper_id,
                QueueItem.state.in_((QueueItemState.QUEUED, QueueItemState.RUNNING)),
            )
        )
    ).first()
    return row is not None


async def enqueue_embedding_backfill(
    session: AsyncSession, papers: list[Paper], *, enqueued_by: UUID | None
) -> int:
    """Enqueue one ``reprocess`` item per paper restricted to the ``embed`` analysis sub-step
    (``steps = [analyze]``, ``analysis_substeps = [embed]``, priority 80). Papers that already have
    a queued or running item are skipped; a parked ``needs_pdf`` item is reused by the enqueuer,
    like the labelling backfill does (the paper stays ``needs_pdf`` and a later PDF upload
    still resumes it). Returns how many items were enqueued."""
    enqueued = 0
    for paper in papers:
        if await _queued_or_running_item_exists(session, paper.id):
            continue
        await enqueue_reprocess(
            session,
            paper_id=paper.id,
            depth=paper.min_depth,
            steps=[StepName.ANALYZE],
            substeps=[AnalysisSubstepName.EMBED],
            enqueued_by=enqueued_by,
        )
        enqueued += 1
    return enqueued
