"""The ``label`` analysis sub-step (design §6.5c, §4.5; planning sprint 3 T32; R3 manual pools).

For each **active, auto-labelled (non-archived, ``auto_label = true``) pool** the sub-step makes
one ``label_paper`` call: the prompt
carries the pool (name/description/guidance), the paper (title, year, effective type, and — on the
full-text basis — the latest summary's tldr and contributions, written by the ``summarize``
sub-step earlier in the same ``analyze`` run) plus the abstract, and the pool's candidate labels
(:func:`paperz.labels.candidates.select_candidates`: all labels, or top-K by embedding similarity
plus the most used ones for pools larger than ``labels.top_k``). The output
(:class:`~paperz.schemas.llm_outputs_labels.LabelPaperOutput`) is resolved against the pool:

- existing-label names map through aliases and ``merged_into`` chains
  (:func:`paperz.labels.dedup.resolve_label_name`); an unknown "existing" name is treated as a
  proposed new label, never silently dropped;
- proposed new labels go through the dedup thresholds
  (:func:`paperz.labels.dedup.resolve_proposed_label`): exact name/alias match, then cosine
  ``>= auto_merge`` → existing, ``>= ask_llm`` → ``label_dedup`` call, else created
  (``created_by = llm``, embedding stored, ``LabelCreated`` published).

Writes (per pool, via :func:`paperz.labels.apply.apply_pool_labelling`): the paper's LLM
``paper_labels`` rows of the pool are replaced (human rows never touched; human-``rejected``
labels never re-added; capped at ``max_labels_per_paper``, highest confidence first) and the
``paper_pool_labelings`` row is upserted (model, composite ``prompt_version`` incl. the basis,
pool version, ``stale = false``).

**Manual pools (R3, ``auto_label = false``, e.g. the seeded "My labels") are never labelled by
the LLM:** both paths (full-text and abstract — the latter also runs from the ``pdf_search``
hook before parking) load only the auto-labelled pools, so a manual pool gets no ``label_paper``
call and no ``paper_pool_labelings`` row, and its labels are never candidates in any prompt.
Its labelling is always current (see
:func:`paperz.pipeline.steps.analyze.currency.label_pool_staleness`).

**Basis (U2, same predicate as the type classification):** the full-text path
(:meth:`LabelSubstep.run`) records the plain composite ``prompt_version``; the abstract path
(:meth:`LabelSubstep.run_from_abstract` — the ``analyze`` step's no-text/no-PDF branch and the
``pdf_search`` hook before parking) sends title + abstract only (no tldr/contributions) and
appends ``|basis=abstract``. Currency (see
:func:`paperz.pipeline.steps.analyze.currency.label_pool_staleness`): current when every active
pool's labelling matches the current model, prompt version, pool version and the expected basis —
abstract only while the paper has no text and no PDF — so an abstract-basis labelling is redone
from the full text after a PDF upload + parse. **No pools → the sub-step is current and makes no
call.**

``LlmUnavailable`` propagates (the runner defers the item); a permanent ``LlmError`` fails the
item like the other sub-steps (the orchestrator wraps it with the sub-step name).
"""

from collections.abc import Awaitable, Callable, Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.events import LabelCreated
from paperz.contracts.labels import LabelCreatedBy, LabelDedupThresholds
from paperz.contracts.llm import PromptRepo
from paperz.labels.apply import LabelAssignment, apply_pool_labelling
from paperz.labels.candidates import (
    build_name_index,
    load_auto_label_pools,
    load_pool_aliases,
    load_pool_labels,
    paper_text_for_embedding,
    resolve_label_name,
    select_candidates,
)
from paperz.labels.dedup import load_dedup_thresholds, load_labels_top_k, resolve_proposed_label
from paperz.llm.defaults.labels import (
    LabelledPaperView,
    LabelPaperInput,
    LabelPoolView,
    load_and_render_label_paper,
)
from paperz.llm.settings import SettingsReader
from paperz.models.analysis import PaperType, Summary
from paperz.models.labels import LabelPool
from paperz.models.papers import Paper
from paperz.pipeline.steps.analyze.common import (
    current_model,
    current_prompt_version,
    effective_classification,
    latest_summary,
    load_paper,
    load_sections,
    paper_abstract,
)
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    label_pool_staleness,
    split_embedding_model,
    with_basis,
)
from paperz.schemas.analysis import ClassificationBasis
from paperz.schemas.llm_outputs_labels import LabelPaperOutput, ProposedNewLabel

__all__ = ["LabelSubstep"]


class LabelSubstep:
    """Labels the paper into every active pool (one ``label_paper`` call per pool)."""

    name = AnalysisSubstepName.LABEL

    def __init__(self, *, prompts: PromptRepo, settings_reader: SettingsReader) -> None:
        self._prompts = prompts
        self._settings_reader = settings_reader

    async def _prompt_version(
        self, task: LlmTask, taxonomy_versions: Mapping[str, int] | None
    ) -> str:
        """The current composite ``prompt_version`` of ``task`` via the injected ``PromptRepo``."""
        return await current_prompt_version(self._prompts, task, taxonomy_versions)

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """Delegates to the shared currency rule (:mod:`paperz.pipeline.steps.analyze.currency`)
        — the single implementation of "is this output current", which the API's per-output
        staleness markers also read. Current when every active **auto-labelled** pool (R3:
        manual pools are ignored — their labelling is always current) has a non-stale labelling
        with the current ``label_paper`` model, the current composite ``prompt_version`` (basis
        part included) and the pool's current version; with no auto-labelled pools, vacuously
        current."""
        states = await analysis_output_staleness(
            ctx.session,
            ctx.paper_id,
            substeps=(AnalysisSubstepName.LABEL,),
            models={
                LlmTask.LABEL_PAPER: await current_model(self._settings_reader, LlmTask.LABEL_PAPER)
            },
            prompt_version_for=self._prompt_version,
            include_pending=True,
        )
        return states[0].current

    async def run(self, ctx: AnalysisContext) -> None:
        """The full-text path: the latest summary's tldr and contributions go into the prompt,
        plain composite ``prompt_version``. The orchestrator only calls this for papers with
        parsed text."""
        await self._run(ctx, ClassificationBasis.FULL_TEXT)

    async def run_from_abstract(self, ctx: AnalysisContext) -> None:
        """The abstract path (no parsed text and no PDF — a paper parked at ``pdf_search``):
        title + abstract only, ``|basis=abstract`` in the ``prompt_version``. Used by the
        ``analyze`` step's no-text/no-PDF branch and by the ``pdf_search`` hook."""
        await self._run(ctx, ClassificationBasis.ABSTRACT)

    async def _paper_view(
        self, session: AsyncSession, paper: Paper, abstract: str, basis: ClassificationBasis
    ) -> LabelledPaperView:
        """The typed paper view of the ``label_paper`` prompt. On the full-text basis the latest
        summary's tldr and contributions are included (the ``summarize`` sub-step ran earlier in
        the same ``analyze`` run); on the abstract basis only title/abstract carry signal."""
        type_key: str | None = None
        effective = await effective_classification(session, paper.id, include_pending=True)
        if effective is not None:
            primary = await session.get(PaperType, effective.primary_type_id)
            if primary is not None:
                type_key = primary.key
        tldr = ""
        contributions: tuple[str, ...] = ()
        if basis is ClassificationBasis.FULL_TEXT:
            summary: Summary | None = await latest_summary(session, paper.id, include_pending=True)
            if summary is not None:
                tldr = summary.tldr or ""
                raw_contributions = (summary.content or {}).get("contributions")
                if isinstance(raw_contributions, list):
                    contributions = tuple(str(item) for item in raw_contributions)
        return LabelledPaperView(
            title=paper.title or "",
            abstract=abstract,
            year=paper.year,
            type=type_key,
            tldr=tldr,
            contributions=contributions,
        )

    async def _run(self, ctx: AnalysisContext, basis: ClassificationBasis) -> None:
        session = ctx.session
        paper = await load_paper(session, ctx.paper_id)
        # R3: only pools the LLM may label (``auto_label = true``). Manual pools are skipped
        # entirely: no ``label_paper`` call, no ``paper_pool_labelings`` row — only humans put
        # their labels on papers (the ``pdf_search`` abstract hook runs this same method).
        pools = await load_auto_label_pools(session)
        if not pools:
            return  # no auto-label pools: current, no call
        model = await current_model(self._settings_reader, LlmTask.LABEL_PAPER)
        embed_model = await current_model(self._settings_reader, LlmTask.EMBED)
        base_version = await current_prompt_version(self._prompts, LlmTask.LABEL_PAPER)
        # Per-pool currency (the shared rule): only pools whose labelling is not current are
        # (re)labelled in this run.
        per_pool = await label_pool_staleness(
            session, paper, model=model, base_prompt_version=base_version, pools=pools
        )
        todo = [state for state in per_pool if not state.current]
        if not todo:
            return
        thresholds = await load_dedup_thresholds(session)
        top_k = await load_labels_top_k(session)
        sections = await load_sections(session, paper.id)
        abstract = paper_abstract(paper, sections)
        paper_view = await self._paper_view(session, paper, abstract, basis)
        embedding_loaded = False
        paper_embedding: list[float] | None = None

        async def get_paper_embedding() -> list[float] | None:
            # The paper embedding when it was produced by the current embed model, else a fresh
            # embedding of title + abstract (lazily — only large pools need it).
            nonlocal embedding_loaded, paper_embedding
            if not embedding_loaded:
                embedding_loaded = True
                stored_model, _basis = split_embedding_model(paper.embedding_model)
                if paper.embedding is not None and stored_model == embed_model:
                    paper_embedding = paper.embedding
                else:
                    text = paper_text_for_embedding(paper, abstract)
                    if text.strip():
                        result = await ctx.llm.embed([text], paper_id=paper.id)
                        paper_embedding = result.vectors[0]
            return paper_embedding

        for state in todo:
            await self._label_pool(
                ctx,
                paper,
                state.pool,
                paper_view,
                get_paper_embedding,
                basis,
                embed_model,
                thresholds,
                top_k,
            )

    async def _label_pool(
        self,
        ctx: AnalysisContext,
        paper: Paper,
        pool: LabelPool,
        paper_view: LabelledPaperView,
        get_paper_embedding: Callable[[], Awaitable[list[float] | None]],
        basis: ClassificationBasis,
        embed_model: str,
        thresholds: LabelDedupThresholds,
        top_k: int,
    ) -> None:
        """One ``label_paper`` call for ``pool`` plus the dedup of its proposed new labels and
        the write of the pool's rows."""
        session = ctx.session
        labels = await load_pool_labels(session, pool.id)
        all_labels = await load_pool_labels(session, pool.id, include_merged=True)
        aliases = await load_pool_aliases(session, pool.id)
        name_index, by_id = build_name_index(all_labels, aliases)
        candidates = await select_candidates(
            session,
            labels=labels,
            aliases=aliases,
            llm=ctx.llm,
            embed_model=embed_model,
            paper_embedding=get_paper_embedding,
            top_k=top_k,
        )
        labelling_input = LabelPaperInput(
            pool=LabelPoolView(
                name=pool.name,
                description=pool.description or "",
                guidance=pool.guidance or "",
            ),
            paper=paper_view,
            candidates=candidates,
            max_labels=max(1, pool.max_labels_per_paper),
            abstract_basis=basis is ClassificationBasis.ABSTRACT,
        )
        messages, version = await load_and_render_label_paper(self._prompts, labelling_input)
        version = with_basis(version, basis)
        result = await ctx.llm.complete_structured(
            task=LlmTask.LABEL_PAPER,
            messages=messages,
            output_model=LabelPaperOutput,
            prompt_version=version,
            paper_id=paper.id,
        )
        output = result.output
        assignments: list[LabelAssignment] = []
        proposed: list[ProposedNewLabel] = list(output.new_labels)
        for entry in output.existing_labels:
            label = resolve_label_name(entry.name, name_index, by_id)
            if label is None:
                # Unknown "existing" name: treated as a proposed new label (never dropped); the
                # rationale is the only description available.
                proposed.append(
                    ProposedNewLabel(
                        name=entry.name, description=entry.rationale, rationale=entry.rationale
                    )
                )
            else:
                assignments.append(
                    LabelAssignment(
                        label=label, confidence=entry.confidence, rationale=entry.rationale
                    )
                )
        for proposal in proposed:
            resolved = await resolve_proposed_label(
                session,
                llm=ctx.llm,
                prompts=self._prompts,
                pool=pool,
                name=proposal.name,
                description=proposal.description,
                labels=labels,
                name_index=name_index,
                by_id=by_id,
                thresholds=thresholds,
                embed_model=embed_model,
                paper=paper,
            )
            if resolved is None:
                continue
            label, created = resolved
            assignments.append(
                LabelAssignment(label=label, confidence=None, rationale=proposal.rationale)
            )
            if created:
                # Published after the row exists (create_label flushed it).
                await ctx.publish(
                    LabelCreated(
                        label_id=label.id,
                        pool_id=pool.id,
                        name=label.name,
                        created_by=LabelCreatedBy.LLM,
                    )
                )
        await apply_pool_labelling(
            session,
            paper_id=paper.id,
            pool=pool,
            assignments=assignments,
            model=result.usage.model,
            prompt_version=version,
        )
