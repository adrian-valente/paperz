"""The ``check_references`` analysis sub-step (R6; design §6.4 step 3, §6.5, §12; planning
2026-12-04-sprint-4.md "Follow-up round R4-R7", row References).

The deterministic layer (``paperz.references``) decided the clear reference cases at parse
time and recorded every **ambiguous** item as a pending ``reference_checks`` row. This
sub-step sends **one batched call per paper** (chunked at
:data:`~paperz.contracts.references.CHECKS_PER_CALL` when very many) through
``LlmClient.complete_structured`` with task ``LlmTask.CHECK_REFERENCES`` (default model
``mistral/mistral-large-4``; usage recorded with the paper id): per item the reference as
written (title, authors, year, venue, URL, identifiers) and the candidate (title, authors,
year, venue, identifiers, source). Output per item: ``verdict`` (``same_work`` |
``different_work`` | ``not_a_reference``), ``basis`` (the positive evidence behind a
``different_work``: ``contradicting_written_entry`` | ``implausible_candidate`` | ``none``),
``kind`` (paper | book | report | software | web |
dataset | other), ``confidence``, short ``reason``. The prompt says blog posts,
documentation, press articles, software repositories and datasets cited with a link are
legitimate references.

Applying a verdict (:mod:`paperz.references.apply`): ``same_work`` keeps/creates the link;
``different_work`` removes the link and keeps the reference as written (raw, with its URL) -
R6c: only with the positive evidence the model stated as ``basis``
(``implausible_candidate``, or ``contradicting_written_entry`` with a strong written title
match), otherwise the verdict is only recorded and the link stays; a stub created only for
that link is deleted when it was never processed, is not a seed, has
no other citing edge and was not added by a user (otherwise only unlinked, and reported);
``not_a_reference`` deletes the edge. Human citation types on an edge are never lost.

**Currency:** :meth:`is_current` is true when the paper has **no pending check** (papers
without a parse produce no checks, so they are vacuously current). The rule lives in
:mod:`paperz.pipeline.steps.analyze.currency` like the other sub-steps'.

The sub-step runs **before** ``classify_citations`` and before ``explore``
(:data:`~paperz.contracts.analysis.ANALYSIS_ORDER`), so citation types are classified on the
cleaned list and a wrong link is never explored. ``LlmUnavailable`` propagates (the runner
defers the item - the pending checks stay pending); ``LlmError`` fails the item. Items the
model did not answer stay pending (never decided wrongly). The sub-step writes only in
``ctx.session`` and never commits.
"""

import asyncio
import json
import logging
from typing import cast

from paperz.admin.models import get_llm_models
from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import (
    LlmUnavailable,
)
from paperz.contracts.llm import (
    PromptTemplate as ContractPromptTemplate,
)
from paperz.contracts.references import CHECKS_PER_CALL
from paperz.llm.defaults.references import (
    CheckReferencesInput,
    CheckReferencesItem,
    render_check_references,
)
from paperz.llm.prompts import prompt_version
from paperz.models.papers import Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.steps.analyze.currency import (
    analysis_output_staleness,
    session_active_template,
)
from paperz.references.apply import apply_verdict
from paperz.references.checks import check_input_items, pending_checks
from paperz.schemas.llm_outputs import output_model_for
from paperz.schemas.llm_outputs_references import (
    CheckReferencesItemOutput,
    CheckReferencesOutput,
)

__all__ = ["RETRY_CHECKS_PER_CALL", "CheckReferencesSubstep"]

logger = logging.getLogger(__name__)

#: Batch size of the single retry for items the model did not answer.
RETRY_CHECKS_PER_CALL = 10


class CheckReferencesSubstep:
    """The ``check_references`` sub-step of ``analyze`` (implements ``AnalysisSubstep``)."""

    name = AnalysisSubstepName.CHECK_REFERENCES

    async def is_current(self, ctx: AnalysisContext) -> bool:
        """Delegates to the shared currency rule - true when the paper has no pending
        ``reference_checks`` row."""
        states = await analysis_output_staleness(
            ctx.session,
            ctx.paper_id,
            substeps=(AnalysisSubstepName.CHECK_REFERENCES,),
        )
        return states[0].current

    async def run(self, ctx: AnalysisContext) -> None:
        """Decide the paper's pending checks in one batched call per chunk and apply the
        verdicts."""
        session = ctx.session
        paper = await session.get(Paper, ctx.paper_id)
        if paper is None:
            raise LookupError(f"paper {ctx.paper_id} not found")
        rows = await pending_checks(session, ctx.paper_id)
        if not rows:
            return
        models = await get_llm_models(session)
        model = models[LlmTask.CHECK_REFERENCES]
        template = await session_active_template(session, LlmTask.CHECK_REFERENCES)
        version = prompt_version(LlmTask.CHECK_REFERENCES, template, None)
        output_model = cast(type[CheckReferencesOutput], output_model_for(LlmTask.CHECK_REFERENCES))

        verdicts = await self._collect_verdicts(
            ctx, paper, rows, model, template, version, output_model
        )
        for row, verdict in verdicts.items():
            await apply_verdict(
                session,
                row,
                verdict=verdict.verdict,
                basis=verdict.basis.value,
                work_kind=verdict.kind.value,
                confidence=verdict.confidence,
                reason=verdict.reason,
                model=model,
                prompt_version=version,
            )
        await session.flush()
        logger.info(
            "check_references: paper %s: decided %d of %d pending check(s) with %s",
            ctx.paper_id,
            len(verdicts),
            len(rows),
            model,
        )

    async def _collect_verdicts(
        self,
        ctx: AnalysisContext,
        paper: Paper,
        rows: list[ReferenceCheck],
        model: str,
        template: ContractPromptTemplate,
        version: str,
        output_model: type[CheckReferencesOutput],
    ) -> dict[ReferenceCheck, CheckReferencesItemOutput]:
        """All verdicts of the paper's pending checks: chunks of
        :data:`~paperz.contracts.references.CHECKS_PER_CALL` run concurrently (the client gates
        provider parallelism); unanswered items are retried once in a smaller batch and stay
        pending afterwards. ``LlmUnavailable`` wins over any ``LlmError`` (the item defers)."""
        items = check_input_items(rows)
        by_item_id = {item.item_id: row for item, row in zip(items, rows, strict=True)}

        async def call_chunk(
            chunk: list[CheckReferencesItem],
        ) -> dict[str, CheckReferencesItemOutput]:
            inp = CheckReferencesInput(
                paper_title=paper.title or "(untitled)",
                paper_year=paper.year,
                items=tuple(chunk),
            )
            messages = render_check_references(template, inp)
            messages[-1]["content"] += "\nItem ids: " + json.dumps([item.item_id for item in chunk])
            result = await ctx.llm.complete_structured(
                task=LlmTask.CHECK_REFERENCES,
                messages=messages,
                output_model=output_model,
                prompt_version=version,
                paper_id=ctx.paper_id,
            )
            out: dict[str, CheckReferencesItemOutput] = {}
            for answered in result.output.items:
                if answered.item_id in by_item_id and answered.item_id not in out:
                    out[answered.item_id] = answered
            return out

        async def call_batch(
            chunk_items: list[CheckReferencesItem],
        ) -> tuple[dict[str, CheckReferencesItemOutput], list[CheckReferencesItem]]:
            verdicts = await call_chunk(chunk_items)
            missing = [item for item in chunk_items if item.item_id not in verdicts]
            return verdicts, missing

        chunks: list[list[CheckReferencesItem]] = [
            items[start : start + CHECKS_PER_CALL]
            for start in range(0, len(items), CHECKS_PER_CALL)
        ]
        results = await asyncio.gather(
            *(call_batch(chunk) for chunk in chunks), return_exceptions=True
        )
        for result in results:
            if isinstance(result, LlmUnavailable):
                raise result
        verdicts: dict[str, CheckReferencesItemOutput] = {}
        missing: list[CheckReferencesItem] = []
        for result in results:
            if isinstance(result, BaseException):
                raise result  # LlmError fails the item
            chunk_verdicts, chunk_missing = result
            verdicts.update(chunk_verdicts)
            missing.extend(chunk_missing)
        if missing:
            retry_chunks: list[list[CheckReferencesItem]] = [
                missing[start : start + RETRY_CHECKS_PER_CALL]
                for start in range(0, len(missing), RETRY_CHECKS_PER_CALL)
            ]
            retry_results = await asyncio.gather(
                *(call_batch(chunk) for chunk in retry_chunks), return_exceptions=True
            )
            for result in retry_results:
                if isinstance(result, LlmUnavailable):
                    raise result
            for result in retry_results:
                if isinstance(result, BaseException):
                    raise result
                chunk_verdicts, chunk_missing = result
                verdicts.update(chunk_verdicts)
                for item in chunk_missing:
                    if item.item_id not in verdicts:
                        logger.warning(
                            "check_references: paper %s: item %s unanswered after retry; "
                            "stays pending",
                            ctx.paper_id,
                            item.item_id,
                        )
        return {by_item_id[item_id]: verdict for item_id, verdict in verdicts.items()}
