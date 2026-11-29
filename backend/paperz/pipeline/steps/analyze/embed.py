"""The ``embed`` analysis sub-step (design §6.5e; planning T21a).

Two kinds of vectors, both stored with the producing model in ``embedding_model``:

- the **paper embedding** from title + abstract (with the parsed-abstract fallback) + the latest
  summary's tldr (:func:`~paperz.pipeline.steps.analyze.common.paper_embedding_text`), written to
  ``papers.embedding`` — recomputed every time this sub-step runs (it is one short text, and the
  client's cache makes an unchanged text free);
- the **chunk embeddings** for every ``chunks`` row of the paper whose embedding is NULL or was
  produced by a different model — passed to the client in one call, which batches them internally
  (``llm.embed`` chunks by its embed batch size).

**Currency is summary-aware:** ``papers.embedding_summary_version`` records which ``summaries``
version the paper embedding was computed from, so a re-summarize (new tldr) makes the embedding
outdated without anyone writing ``papers`` early. ``is_current`` is true when the paper embedding
exists with the current embed model, ``embedding_summary_version`` equals the latest summary's
version (``None`` when there is no summary), and no chunk is missing or model-mismatched — so a
re-run after an embedding-model change re-embeds exactly the stale chunks. The model comes from the
``llm.models`` setting (task ``embed``), and the stored ``embedding_model`` is the model the client
actually used (``usage.model``).

This sub-step is the **last** one of the ``analyze`` step and the only one that writes ``papers``
(after its own LLM calls), so no ``papers`` row lock is held while the earlier sub-steps call the
provider (see the orchestrator's transaction strategy).
"""

from sqlalchemy import func, or_, select

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import Chunk
from paperz.pipeline.steps.analyze.common import (
    current_model,
    latest_summary,
    load_paper,
    load_sections,
    paper_embedding_text,
)

__all__ = ["EmbedSubstep"]


class EmbedSubstep:
    """Embeds the paper (title + abstract + tldr) and its not-yet-embedded chunks."""

    name = AnalysisSubstepName.EMBED

    def __init__(self, *, settings_reader: SettingsReader) -> None:
        self._settings_reader = settings_reader

    async def _stale_chunks(self, ctx: AnalysisContext, model: str) -> list[Chunk]:
        return list(
            (
                await ctx.session.execute(
                    select(Chunk)
                    .where(
                        Chunk.paper_id == ctx.paper_id,
                        or_(Chunk.embedding.is_(None), Chunk.embedding_model != model),
                    )
                    .order_by(Chunk.ordinal, Chunk.id)
                )
            )
            .scalars()
            .all()
        )

    async def is_current(self, ctx: AnalysisContext) -> bool:
        session = ctx.session
        paper = await load_paper(session, ctx.paper_id)
        model = await current_model(self._settings_reader, LlmTask.EMBED)
        if paper.embedding is None or paper.embedding_model != model:
            return False
        # The paper embedding must have been computed from the latest summary's tldr.
        summary = await latest_summary(session, paper.id)
        expected_version = summary.version if summary is not None else None
        if paper.embedding_summary_version != expected_version:
            return False
        missing = (
            await session.execute(
                select(func.count())
                .select_from(Chunk)
                .where(
                    Chunk.paper_id == paper.id,
                    or_(Chunk.embedding.is_(None), Chunk.embedding_model != model),
                )
            )
        ).scalar_one()
        return missing == 0

    async def run(self, ctx: AnalysisContext) -> None:
        session = ctx.session
        paper = await load_paper(session, ctx.paper_id)
        model = await current_model(self._settings_reader, LlmTask.EMBED)
        # --- paper embedding (title + abstract + tldr of the latest summary) ----------------
        summary = await latest_summary(session, paper.id)
        sections = await load_sections(session, paper.id)
        text = paper_embedding_text(paper, summary.tldr if summary is not None else None, sections)
        paper_result = await ctx.llm.embed([text], paper_id=paper.id)
        paper.embedding = paper_result.vectors[0]
        paper.embedding_model = paper_result.usage.model
        paper.embedding_summary_version = summary.version if summary is not None else None
        # --- chunk embeddings (only the NULL / model-mismatched ones) -------------------------
        chunks = await self._stale_chunks(ctx, model)
        if chunks:
            result = await ctx.llm.embed([chunk.text for chunk in chunks], paper_id=paper.id)
            for chunk, vector in zip(chunks, result.vectors, strict=True):
                chunk.embedding = vector
                chunk.embedding_model = result.usage.model
        await session.flush()
