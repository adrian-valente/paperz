"""Analysis sub-step contract (design §6.5; planning/2026-11-28-sprint-2.md T21a/T21b).

The ``analyze`` pipeline step is an orchestrator (T21a) that runs ``AnalysisSubstep``s in
``ANALYSIS_ORDER``. T21a implements classify_type, summarize and embed; T21b implements
classify_citations and extract_artifacts; sprint 3's T32 implements label. All code against this
module only. The orchestrator skips names with no registered sub-step.

Rules:
- A sub-step is **skipped when current**: ``is_current`` returns True when its stored output was
  produced with the current model, prompt version and taxonomy version and is not marked stale.
  That makes a crash mid-analyze or a reprocess resume cheaply.
- Sub-steps write their outputs in ``ctx.session`` and never commit (the runner commits the whole
  ``analyze`` step; see ``contracts.pipeline.StepContext``).
- Human rows (``ClassificationSource.HUMAN``) are never modified; the LLM row is still written.
- ``LlmUnavailable`` propagates (the runner defers the item); ``LlmError`` fails the item.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.llm import LlmClient
from paperz.contracts.pipeline import EventPublisher


class AnalysisSubstepName(StrEnum):
    CLASSIFY_TYPE = "classify_type"
    SUMMARIZE = "summarize"
    LABEL = "label"
    CHECK_REFERENCES = "check_references"
    CLASSIFY_CITATIONS = "classify_citations"
    EXTRACT_ARTIFACTS = "extract_artifacts"
    EMBED = "embed"


ANALYSIS_ORDER: tuple[AnalysisSubstepName, ...] = (
    AnalysisSubstepName.CLASSIFY_TYPE,
    AnalysisSubstepName.SUMMARIZE,
    AnalysisSubstepName.LABEL,
    AnalysisSubstepName.CHECK_REFERENCES,
    AnalysisSubstepName.CLASSIFY_CITATIONS,
    AnalysisSubstepName.EXTRACT_ARTIFACTS,
    AnalysisSubstepName.EMBED,
)
"""Order matters: the summary uses the effective type; labelling uses the summary's tldr and
contributions (design §5: type → summary → labels → citation types → embeddings); citation
classification and the paper embedding use the summary's tldr. R6 places ``check_references``
right before ``classify_citations``: citation types are classified on the cleaned reference list,
and the sub-step runs before ``explore``, so a wrong link is never explored."""


@dataclass
class AnalysisContext:
    paper_id: UUID
    queue_item_id: UUID
    session: AsyncSession
    llm: LlmClient
    publish: EventPublisher


class AnalysisSubstep(Protocol):
    name: AnalysisSubstepName

    async def is_current(self, ctx: AnalysisContext) -> bool: ...

    async def run(self, ctx: AnalysisContext) -> None: ...
