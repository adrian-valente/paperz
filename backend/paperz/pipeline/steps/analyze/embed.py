"""The ``embed`` analysis sub-step (design §6.5e; planning T21a, sprint-4 T44).

Two kinds of vectors, both stored with the producing model in ``embedding_model``:

- the **paper embedding** from title + abstract (with the parsed-abstract fallback) + the latest
  summary's tldr (:func:`~paperz.pipeline.steps.analyze.common.paper_embedding_text`), written to
  ``papers.embedding`` — recomputed every time this sub-step runs (it is one short text, and the
  client's cache makes an unchanged text free);
- the **chunk embeddings** for every ``chunks`` row of the paper whose embedding is NULL or was
  produced by a different model — passed to the client in one call, which batches them internally
  (``llm.embed`` chunks by its embed batch size).

**Sprint 4 (T44, objective 5): the sub-step also runs on ``needs_pdf`` papers** — the
``analyze`` step's no-text/no-PDF branch and the ``pdf_search`` hook before parking call
:meth:`EmbedSubstep.run_from_abstract`, which embeds from title + abstract only (there is no
parsed text and no summary yet). The basis rides on ``papers.embedding_model`` as a
``|basis=abstract`` suffix
(:func:`~paperz.pipeline.steps.analyze.currency.embedding_model_with_basis`, the same
convention the ``|basis=`` part of a composite ``prompt_version`` uses for classify_type/label),
so no migration is needed and the currency rule can tell the two apart:
the embedding is redone from the full text once the paper is parsed.

**Currency is summary- and basis-aware:** ``papers.embedding_summary_version`` records which
``summaries`` version the paper embedding was computed from, so a re-summarize (new tldr) makes the
embedding outdated without anyone writing ``papers`` early, and the expected basis follows the
paper's text/PDF state (abstract only while it has neither). ``is_current`` is true when the paper
embedding exists with the current embed model and the expected basis,
``embedding_summary_version`` equals the latest summary's version (``None`` when there is no
summary), and no chunk is missing or model-mismatched — so a re-run after an embedding-model
change re-embeds exactly the stale chunks. The model comes from the
``llm.models`` setting (task ``embed``), and the stored ``embedding_model`` is the model the client
actually used (``usage.model``, with the basis suffix).

This sub-step is the **last** one of the ``analyze`` step and the only one that writes ``papers``
(after its own LLM calls), so no ``papers`` row lock is held while the earlier sub-steps call the
provider (see the orchestrator's transaction strategy).
"""

from sqlalchemy import or_, select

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
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    embedding_model_with_basis,
)
from paperz.schemas.analysis import ClassificationBasis

__all__ = ["EmbedSubstep"]


class EmbedSubstep:
    """Embeds the paper (title + abstract + tldr) and its not-yet-embedded chunks; on a paper
    with no parsed text and no PDF, from title + abstract only (abstract basis)."""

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
        """Delegates to the shared currency rule (:mod:`paperz.pipeline.steps.analyze.currency`)
        — the single implementation of "is this output current", which the API's per-output
        staleness markers also read. Current when the paper embedding exists with the current
        model and the expected basis, was computed from the latest summary's tldr
        (``embedding_summary_version``) and no chunk is missing or model-mismatched."""
        states = await analysis_output_staleness(
            ctx.session,
            ctx.paper_id,
            substeps=(AnalysisSubstepName.EMBED,),
            models={LlmTask.EMBED: await current_model(self._settings_reader, LlmTask.EMBED)},
            include_pending=True,
        )
        return states[0].current

    async def run(self, ctx: AnalysisContext) -> None:
        """The full-text path: title + abstract (parsed fallback) + the latest summary's tldr,
        plus the chunk embeddings."""
        await self._run(ctx, ClassificationBasis.FULL_TEXT)

    async def run_from_abstract(self, ctx: AnalysisContext) -> None:
        """The abstract path (no parsed text and no PDF — a paper parked at ``pdf_search``):
        title + abstract only, no summary tldr and no chunk embeddings (there are no chunks), the
        basis recorded as ``|basis=abstract`` on ``papers.embedding_model``. Used by the
        ``analyze`` step's no-text/no-PDF branch and by the ``pdf_search`` hook."""
        await self._run(ctx, ClassificationBasis.ABSTRACT)

    async def _run(self, ctx: AnalysisContext, basis: ClassificationBasis) -> None:
        session = ctx.session
        paper = await load_paper(session, ctx.paper_id)
        model = await current_model(self._settings_reader, LlmTask.EMBED)
        # --- paper embedding ---------------------------------------------------------------
        if basis is ClassificationBasis.ABSTRACT:
            # No parsed text and no PDF: no summary, no sections — title + abstract only.
            text = paper_embedding_text(paper, None, ())
            summary_version: int | None = None
            chunks: list[Chunk] = []
        else:
            summary = await latest_summary(session, paper.id, include_pending=True)
            sections = await load_sections(session, paper.id)
            text = paper_embedding_text(
                paper, summary.tldr if summary is not None else None, sections
            )
            summary_version = summary.version if summary is not None else None
            # --- chunk embeddings (only the NULL / model-mismatched ones) ---------------------
            chunks = await self._stale_chunks(ctx, model)
        paper_result = await ctx.llm.embed([text], paper_id=paper.id)
        paper.embedding = paper_result.vectors[0]
        paper.embedding_model = embedding_model_with_basis(paper_result.usage.model, basis)
        paper.embedding_summary_version = summary_version
        if chunks:
            result = await ctx.llm.embed([chunk.text for chunk in chunks], paper_id=paper.id)
            for chunk, vector in zip(chunks, result.vectors, strict=True):
                chunk.embedding = vector
                chunk.embedding_model = result.usage.model
        await session.flush()
