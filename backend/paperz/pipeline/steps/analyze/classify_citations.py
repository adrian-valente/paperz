"""The ``classify_citations`` analysis sub-step (design §6.5d; planning T21b).

Classifies **why** the analyzed paper B cites each of its outgoing references (edges
``citations`` with ``citing_id = B``, A = the cited paper), writing one
``citation_classifications`` row per (edge, type, ``source = llm``) — multi-label.

Behaviour (binding):

- **Batching:** edges that have in-text context sentences are sent to the LLM in batches of
  :data:`EDGES_PER_CALL` (20, design §6.5d "~20 edges per call"). Batches run concurrently with
  ``asyncio.gather`` — the ``LlmClient`` itself gates the provider parallelism
  (``llm.max_parallel``) — and all database writes happen sequentially after the calls, so the
  step's session is never used concurrently. If batches fail concurrently, an
  ``LlmUnavailable`` wins over any ``LlmError`` (the item defers instead of failing).
- **Prompt:** the active ``prompt_templates`` row for ``classify_citations`` (shipped default as
  fallback), rendered with T17's documented variables: ``paper_b`` (title, abstract, B's
  *effective* primary type key when known — human row wins over the LLM row), the active
  ``citation_types`` rows, and per edge ``edge_id`` (= ``str(citation.id)``), ``reference``,
  ``cited_title``/``cited_abstract`` (A, truncated), ``s2_intent`` (S2 intents stored in
  ``citations.contexts``, when present) and ``contexts`` (``{sentence, section_kind, page}``).
  The batch's edge ids are additionally appended to the user message as a JSON list, so
  echo-based models (and the E2E mock LLM) can return one item per edge.
- **Edges without contexts** (a reference never cited inline, or no stored context) get one
  ``background`` LLM row with confidence :data:`DEFAULT_BACKGROUND_CONFIDENCE` (0.2) and **no
  LLM call** (design §6.5d).
- **Answer matching:** output edges are matched by the echoed ``edge_id``. Unknown echoed ids are
  ignored; batch edges with no matching answer are retried **once** in smaller batches
  (:data:`RETRY_EDGES_PER_CALL`), then defaulted to ``background`` at low confidence. Answers whose
  type keys are not in the active taxonomy fall back to ``background`` the same way.
- **Writing:** the ``llm`` rows of each edge that received a verdict are *replaced* (delete +
  insert for those edges only, so ``stale`` is cleared and multi-label rows coexist per
  (citation, type, source)); edges without a verdict (e.g. no-context edges while no
  ``background`` type is active) keep their existing rows. ``human`` rows are never touched. Each
  row stores ``model``, ``prompt_version`` (template + one entry per active taxonomy key) and
  ``citation_type_version`` (the version of the assigned type's row). With no active
  ``citation_types`` at all, ``run`` raises ``LlmError`` (taxonomy invariant).
- **Currency:** :meth:`ClassifyCitationsSubstep.is_current` is true when every outgoing citation
  has at least one non-``stale`` ``llm`` row whose model and ``citation_type_version`` match and
  whose ``prompt_version`` matches when its type key is still active (a deactivated key can never
  appear in the composite, so such rows are governed by the ``stale`` flag instead — this keeps a
  deactivated ``background`` from leaving no-context edges permanently not-current). A paper with
  no outgoing citations is vacuously current.

``LlmUnavailable`` propagates (the runner defers the item); ``LlmError`` fails it. The sub-step
writes only in ``ctx.session`` and never commits.
"""

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import get_llm_models
from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, LlmTask, SectionKind
from paperz.contracts.llm import (
    LlmError,
    LlmUnavailable,
)
from paperz.contracts.llm import (
    PromptTemplate as ContractPromptTemplate,
)
from paperz.llm.defaults import DEFAULT_TEMPLATES_BY_TASK
from paperz.llm.prompts import prompt_version, render_prompt
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
)
from paperz.models.llm import PromptTemplate
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.analyze.common import citation_type_versions
from paperz.schemas.llm_outputs import classify_citations_output_model

__all__ = [
    "DEFAULT_BACKGROUND_CONFIDENCE",
    "EDGES_PER_CALL",
    "RETRY_EDGES_PER_CALL",
    "ClassifyCitationsSubstep",
]

logger = logging.getLogger(__name__)

#: Edges per ``classify_citations`` call (design §6.5d: ~20 edges per call).
EDGES_PER_CALL = 20
#: Batch size of the single retry for edges the model did not answer.
RETRY_EDGES_PER_CALL = 10
#: Confidence of the default ``background`` label (no contexts, or no usable model answer).
DEFAULT_BACKGROUND_CONFIDENCE = 0.2
#: Truncation of A's abstract in the prompt.
MAX_CITED_ABSTRACT_CHARS = 2000

#: Rationale stored on no-context edges (no LLM call was made for them).
NO_CONTEXT_RATIONALE = (
    "No in-text citation context is stored for this edge; defaulted to background "
    f"with confidence {DEFAULT_BACKGROUND_CONFIDENCE} (design §6.5d)."
)
#: Rationale stored when the model's answer could not be used (missing echo / unknown types).
FALLBACK_RATIONALE = (
    "The model returned no usable classification for this edge (after one retry); "
    f"defaulted to background with confidence {DEFAULT_BACKGROUND_CONFIDENCE}."
)


#: One edge of the classification input.
@dataclass(frozen=True)
class _Edge:
    citation: Citation
    cited: Paper | None
    edge_id: str
    reference: str
    contexts: list[dict[str, Any]]
    s2_intent: str | None


#: One LLM verdict per edge: (type keys, confidence, rationale).
_Verdict = tuple[list[str], float, str]


@dataclass(frozen=True)
class _Runtime:
    """The current LLM inputs of this sub-step: model, template, taxonomy, version string."""

    model: str
    template: ContractPromptTemplate
    citation_types: list[CitationType]
    prompt_version: str

    @property
    def active_by_key(self) -> dict[str, CitationType]:
        return {t.key: t for t in self.citation_types}


@dataclass(frozen=True)
class _PromptEnv:
    """Immutable prompt inputs shared by all batches of one run."""

    paper_title: str
    paper_abstract: str
    paper_type: str | None
    template: ContractPromptTemplate
    citation_types: list[CitationType]
    prompt_version: str
    output_model: type[BaseModel]


def _normalize_contexts(raw: Any) -> tuple[list[dict[str, Any]], str | None]:
    """Normalize ``citations.contexts`` into the prompt's variable shape.

    Two shapes occur (design §4.3): the merged **list** of ``{"sentence", "section_kind",
    "page", "source"}`` elements (T20's parse step), and the sprint-1 **dict**
    ``{source: {"contexts": [str], "intents": [str], ...}}`` written by ``resolve``. Returns the
    prompt context entries plus the S2 intent hint (joined), if any. Plain-string contexts (S2)
    carry no section, so they get ``section_kind = "other"``.
    """
    contexts: list[dict[str, Any]] = []
    intents: list[str] = []
    if isinstance(raw, list):
        for item in raw:
            sentence = item.get("sentence") if isinstance(item, dict) else None
            if isinstance(sentence, str) and sentence:
                kind = item.get("section_kind") if isinstance(item, dict) else None
                page = item.get("page") if isinstance(item, dict) else None
                contexts.append(
                    {
                        "sentence": sentence,
                        "section_kind": kind if isinstance(kind, str) else SectionKind.OTHER.value,
                        "page": page if isinstance(page, int) else None,
                    }
                )
            elif isinstance(item, str) and item:
                contexts.append(
                    {"sentence": item, "section_kind": SectionKind.OTHER.value, "page": None}
                )
    elif isinstance(raw, dict):
        for entry in raw.values():
            if not isinstance(entry, dict):
                continue
            for sentence in entry.get("contexts") or []:
                if isinstance(sentence, str) and sentence:
                    contexts.append(
                        {
                            "sentence": sentence,
                            "section_kind": SectionKind.OTHER.value,
                            "page": None,
                        }
                    )
            for intent in entry.get("intents") or []:
                if isinstance(intent, str) and intent:
                    intents.append(intent)
    return contexts, (", ".join(dict.fromkeys(intents)) or None)


async def _active_template(session: AsyncSession, task: LlmTask) -> ContractPromptTemplate:
    """The active ``prompt_templates`` row for ``task`` as the frozen contract template; the
    shipped T17 default when the table has no active row (same fallback as the eval harness)."""
    row = (
        await session.execute(
            select(PromptTemplate).where(
                PromptTemplate.task == task, PromptTemplate.active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if row is not None:
        return ContractPromptTemplate(
            task=row.task, version=row.version, system=row.system, user=row.user
        )
    return DEFAULT_TEMPLATES_BY_TASK[task]


async def _runtime(session: AsyncSession, task: LlmTask) -> _Runtime:
    """Model (from the ``llm.models`` setting, the same reader the LLM client uses), active
    template, active citation taxonomy and the composite ``prompt_version`` for this run."""
    models = await get_llm_models(session)
    template = await _active_template(session, task)
    citation_types = list(
        (
            await session.execute(
                select(CitationType).where(CitationType.active.is_(True)).order_by(CitationType.key)
            )
        )
        .scalars()
        .all()
    )
    # One composite entry per active key (same as classify_type's paper_types entries), so a
    # NEW active key at the same max version is also detected as a prompt change.
    return _Runtime(
        model=models[task],
        template=template,
        citation_types=citation_types,
        prompt_version=prompt_version(task, template, citation_type_versions(citation_types)),
    )


async def _outgoing_edges(session: AsyncSession, paper_id: UUID) -> list[_Edge]:
    """All outgoing citations of the paper with their cited paper (LEFT JOIN: ``cited_id`` may be
    NULL for unresolved references), in a stable order."""
    rows = (
        await session.execute(
            select(Citation, Paper)
            .join(Paper, Paper.id == Citation.cited_id, isouter=True)
            .where(Citation.citing_id == paper_id)
            .order_by(Citation.created_at, Citation.id)
        )
    ).all()
    edges: list[_Edge] = []
    for citation, cited in rows:
        contexts, s2_intent = _normalize_contexts(citation.contexts)
        reference = citation.raw_reference or (cited.title if cited is not None else None)
        edges.append(
            _Edge(
                citation=citation,
                cited=cited,
                edge_id=str(citation.id),
                reference=reference or str(citation.id),
                contexts=contexts,
                s2_intent=s2_intent,
            )
        )
    return edges


async def _effective_type_key(session: AsyncSession, paper_id: UUID) -> str | None:
    """B's effective primary paper-type key (``human`` row wins over ``llm``), when classified."""
    rows = (
        (
            await session.execute(
                select(PaperClassification).where(PaperClassification.paper_id == paper_id)
            )
        )
        .scalars()
        .all()
    )
    by_source = {row.source: row for row in rows}
    effective = by_source.get(ClassificationSource.HUMAN) or by_source.get(ClassificationSource.LLM)
    if effective is None:
        return None
    paper_type = await session.get(PaperType, effective.primary_type_id)
    return paper_type.key if paper_type is not None else None


class ClassifyCitationsSubstep:
    """The ``classify_citations`` sub-step of ``analyze`` (implements ``AnalysisSubstep``)."""

    name = AnalysisSubstepName.CLASSIFY_CITATIONS

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """True when every outgoing citation has a non-stale ``llm`` row with the current model,
        ``prompt_version`` and per-type ``citation_type_version`` (see module docstring)."""
        session = ctx.session
        edges = await _outgoing_edges(session, ctx.paper_id)
        if not edges:
            return True
        runtime = await _runtime(session, LlmTask.CLASSIFY_CITATIONS)
        active_by_key = runtime.active_by_key
        # every taxonomy row (stored rows may point at a non-active version)
        all_types = (await session.execute(select(CitationType))).scalars().all()
        type_by_id = {t.id: t for t in all_types}
        edge_ids = [edge.citation.id for edge in edges]
        rows = (
            (
                await session.execute(
                    select(CitationClassification).where(
                        CitationClassification.citation_id.in_(edge_ids),
                        CitationClassification.source == ClassificationSource.LLM,
                    )
                )
            )
            .scalars()
            .all()
        )
        by_edge: dict[UUID, list[CitationClassification]] = {}
        for row in rows:
            by_edge.setdefault(row.citation_id, []).append(row)
        for edge in edges:
            edge_rows = by_edge.get(edge.citation.id, [])
            if not edge_rows:
                return False
            for row in edge_rows:
                type_row = type_by_id.get(row.citation_type_id)
                if type_row is None:
                    return False
                if row.stale or row.model != runtime.model:
                    return False
                active = active_by_key.get(type_row.key)
                if active is not None:
                    # The key still has an active version: the row must match it and the
                    # composite prompt_version (which lists one entry per active key).
                    if row.citation_type_version != active.version:
                        return False
                    if row.prompt_version != runtime.prompt_version:
                        return False
                else:
                    # The key was deactivated entirely, so it can never appear in the composite
                    # prompt_version; such a row's currency is governed by the stale flag
                    # (remark_stale marks it when the key is deactivated) and its own version.
                    if row.citation_type_version != type_row.version:
                        return False
        return True

    async def run(self, ctx: AnalysisContext) -> None:
        """Classify every outgoing citation of the paper and replace its ``llm`` rows."""
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        runtime = await _runtime(session, LlmTask.CLASSIFY_CITATIONS)
        active_by_key = runtime.active_by_key
        edges = await _outgoing_edges(session, ctx.paper_id)
        if not edges:
            return
        if not active_by_key:
            raise LlmError(
                "classify_citations: no active citation_types rows — seed the taxonomy before "
                "analyzing"
            )
        background = active_by_key.get("background")
        paper_type_key = await _effective_type_key(session, ctx.paper_id)

        verdicts: dict[str, _Verdict] = {}
        # Edges without contexts: background at low confidence, no LLM call.
        llm_edges: list[_Edge] = []
        for edge in edges:
            if edge.contexts:
                llm_edges.append(edge)
            elif background is not None:
                verdicts[edge.edge_id] = (
                    [background.key],
                    DEFAULT_BACKGROUND_CONFIDENCE,
                    NO_CONTEXT_RATIONALE,
                )

        # Batches of EDGES_PER_CALL run concurrently; the client gates provider parallelism.
        batches = [
            llm_edges[start : start + EDGES_PER_CALL]
            for start in range(0, len(llm_edges), EDGES_PER_CALL)
        ]
        env = _PromptEnv(
            paper_title=paper.title or "(untitled)",
            paper_abstract=paper.abstract or "",
            paper_type=paper_type_key,
            template=runtime.template,
            citation_types=runtime.citation_types,
            prompt_version=runtime.prompt_version,
            # The output model is built per run with the active citation-type keys as an enum, so
            # a conforming provider cannot return an unknown type key.
            output_model=classify_citations_output_model([t.key for t in runtime.citation_types]),
        )
        results = await asyncio.gather(
            *(self._classify_batch(ctx, batch, env, active_by_key) for batch in batches),
            return_exceptions=True,
        )
        # A provider outage (LlmUnavailable) must defer the item even when another concurrent
        # batch failed permanently (LlmError): the runner treats only ServiceUnavailable as a
        # no-attempt defer, so it wins over any other batch failure.
        for result in results:
            if isinstance(result, LlmUnavailable):
                raise result
        for result in results:
            if isinstance(result, BaseException):
                raise result  # LlmError fails the item
            verdicts.update(result)

        await _write_rows(session, edges, verdicts, runtime)

    async def _classify_batch(
        self,
        ctx: AnalysisContext,
        batch: list[_Edge],
        env: _PromptEnv,
        active_by_key: dict[str, CitationType],
    ) -> dict[str, _Verdict]:
        """One batch: call the LLM, match answers by echoed ``edge_id``, retry the missing edges
        once in a smaller batch, then default them to ``background`` at low confidence."""
        verdicts, missing = await self._call_batch(ctx, batch, env, active_by_key)
        if missing:
            retry_batches = [
                missing[start : start + RETRY_EDGES_PER_CALL]
                for start in range(0, len(missing), RETRY_EDGES_PER_CALL)
            ]
            retry_results = await asyncio.gather(
                *(
                    self._call_batch(ctx, retry_batch, env, active_by_key)
                    for retry_batch in retry_batches
                ),
                return_exceptions=True,
            )
            still_missing: list[_Edge] = []
            for result in retry_results:
                if isinstance(result, LlmUnavailable):
                    raise result  # defer wins over a permanent failure in another batch
            for result in retry_results:
                if isinstance(result, BaseException):
                    raise result
                retry_verdicts, retry_missing = result
                verdicts.update(retry_verdicts)
                still_missing.extend(retry_missing)
            missing = still_missing
        background = active_by_key.get("background")
        for edge in missing:
            if background is not None:
                verdicts[edge.edge_id] = (
                    [background.key],
                    DEFAULT_BACKGROUND_CONFIDENCE,
                    FALLBACK_RATIONALE,
                )
        return verdicts

    async def _call_batch(
        self,
        ctx: AnalysisContext,
        batch: list[_Edge],
        env: _PromptEnv,
        active_by_key: dict[str, CitationType],
    ) -> tuple[dict[str, _Verdict], list[_Edge]]:
        """Render the batch prompt and make one structured call; returns the matched verdicts and
        the batch edges the answer did not cover."""
        edges_vars = [
            {
                "edge_id": edge.edge_id,
                "reference": edge.reference,
                "cited_title": edge.cited.title if edge.cited is not None else None,
                "cited_abstract": (
                    edge.cited.abstract[:MAX_CITED_ABSTRACT_CHARS]
                    if edge.cited is not None and edge.cited.abstract
                    else None
                ),
                "s2_intent": edge.s2_intent,
                "contexts": edge.contexts,
            }
            for edge in batch
        ]
        messages = render_prompt(
            env.template,
            paper_b={
                "title": env.paper_title,
                "abstract": env.paper_abstract,
                "type": env.paper_type,
            },
            citation_types=[
                {
                    "key": t.key,
                    "name": t.name,
                    "description": t.description,
                    "prompt_hint": t.prompt_hint,
                }
                for t in env.citation_types
            ],
            edges=edges_vars,
        )
        # The edge ids as a JSON list, so echo-based models (and the E2E mock LLM) can return one
        # item per edge; the template body already lists each edge with its ``edge_id:`` line.
        messages[-1]["content"] += "\nEdge ids: " + json.dumps(
            [edge_var["edge_id"] for edge_var in edges_vars]
        )
        result = await ctx.llm.complete_structured(
            task=LlmTask.CLASSIFY_CITATIONS,
            messages=messages,
            output_model=env.output_model,
            prompt_version=env.prompt_version,
            paper_id=ctx.paper_id,
        )
        return _match_answers(result.output, batch, active_by_key)


def _match_answers(
    output: Any,
    batch: list[_Edge],
    active_by_key: dict[str, CitationType],
) -> tuple[dict[str, _Verdict], list[_Edge]]:
    """Match the answer's edges to the batch by echoed ``edge_id``; unknown echoed ids and
    duplicates are ignored, edges without an answer are returned as missing. Type keys outside the
    active taxonomy (backstop for non-enforcing clients; the per-run output model already
    constrains them to an enum) fall back to ``background`` at low confidence."""
    by_id = {edge.edge_id: edge for edge in batch}
    background = active_by_key.get("background")
    verdicts: dict[str, _Verdict] = {}
    for classified in output.edges:
        edge = by_id.get(classified.edge_id)
        if edge is None or classified.edge_id in verdicts:
            continue  # unknown echoed id, or a duplicate answer for an already-matched edge
        types = [key for key in dict.fromkeys(classified.types) if key in active_by_key]
        if types:
            verdicts[classified.edge_id] = (types, classified.confidence, classified.rationale)
        elif background is not None:
            verdicts[classified.edge_id] = (
                [background.key],
                DEFAULT_BACKGROUND_CONFIDENCE,
                f"Model answered with no known citation type ({classified.types}); "
                f"{FALLBACK_RATIONALE}",
            )
    missing = [edge for edge in batch if edge.edge_id not in verdicts]
    return verdicts, missing


async def _write_rows(
    session: AsyncSession,
    edges: list[_Edge],
    verdicts: dict[str, _Verdict],
    runtime: _Runtime,
) -> None:
    """Replace the ``llm`` classification rows of the edges that received a verdict: one delete
    for those edges, then one insert per (edge, type). Edges without a verdict keep their
    existing rows. ``human`` rows are never touched (the delete matches only ``source = llm``)."""
    verdict_edge_ids = [edge.citation.id for edge in edges if edge.edge_id in verdicts]
    if verdict_edge_ids:
        await session.execute(
            delete(CitationClassification).where(
                CitationClassification.citation_id.in_(verdict_edge_ids),
                CitationClassification.source == ClassificationSource.LLM,
            )
        )
    active_by_key = runtime.active_by_key
    for edge in edges:
        verdict = verdicts.get(edge.edge_id)
        if verdict is None:
            continue
        types, confidence, rationale = verdict
        for key in types:
            citation_type = active_by_key.get(key)
            if citation_type is None:
                continue
            session.add(
                CitationClassification(
                    citation_id=edge.citation.id,
                    citation_type_id=citation_type.id,
                    confidence=confidence,
                    rationale=rationale,
                    source=ClassificationSource.LLM,
                    model=runtime.model,
                    prompt_version=runtime.prompt_version,
                    citation_type_version=citation_type.version,
                    stale=False,
                )
            )
    await session.flush()
