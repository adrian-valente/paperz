"""Shared seed helpers for the T22 sprint-2 API tests (test_api_s2_*.py).

Same fixture pattern as ``test_api_support.py``: ``api_app`` / ``authed`` / ``client`` / ``db``
are re-exported there; these helpers insert rows directly through the ``db`` session.
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SectionKind,
    SourceName,
)
from paperz.contracts.pipeline import StepName
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperSection,
    PaperType,
    Summary,
)
from paperz.models.llm import LlmUsage, PromptTemplate
from paperz.models.papers import Artifact, Citation, Paper
from paperz.models.queue import QueueItem

DEFAULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "problem": {"type": "string", "title": "Problem", "description": "The problem solved."},
        "key_idea": {"type": "string", "title": "Key idea"},
        "evaluation": {"type": "string", "title": "Evaluation"},
    },
    "required": ["problem", "key_idea"],
}


async def make_paper(db: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    kwargs.setdefault("status", PaperStatus.READY)
    kwargs.setdefault("pdf_status", PdfStatus.FOUND)
    paper = Paper(title=title, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def make_paper_type(
    db: AsyncSession,
    key: str = "method",
    version: int = 1,
    active: bool = True,
    schema: dict[str, Any] | None = None,
) -> PaperType:
    row = PaperType(
        key=key,
        name=key.replace("_", " ").title(),
        description=f"{key} paper",
        summary_schema=schema if schema is not None else DEFAULT_SCHEMA,
        summary_instructions=f"Summarize as a {key} paper.",
        secondary_fields=["limitations"],
        active=active,
        version=version,
    )
    db.add(row)
    await db.flush()
    return row


async def make_citation_type(
    db: AsyncSession, key: str = "uses_method", version: int = 1, active: bool = True
) -> CitationType:
    row = CitationType(
        key=key,
        name=key.replace("_", " ").title(),
        description=f"B uses A's {key}",
        prompt_hint="hint",
        active=active,
        version=version,
    )
    db.add(row)
    await db.flush()
    return row


async def make_classification(
    db: AsyncSession,
    paper: Paper,
    paper_type: PaperType,
    *,
    source: ClassificationSource = ClassificationSource.LLM,
    secondary: list[PaperType] | None = None,
    confidence: float = 0.8,
    rationale: str = "rationale",
    stale: bool = False,
    paper_type_version: int | None = 1,
    prompt_version: str | None = "v1",
    model: str | None = "mistral/mistral-large-4",
) -> PaperClassification:
    row = PaperClassification(
        paper_id=paper.id,
        primary_type_id=paper_type.id,
        secondary_type_ids=[t.id for t in (secondary or [])],
        confidence=confidence,
        rationale=rationale,
        source=source,
        stale=stale,
        paper_type_version=paper_type_version,
        prompt_version=prompt_version,
        model=model,
    )
    db.add(row)
    await db.flush()
    return row


async def make_summary(
    db: AsyncSession,
    paper: Paper,
    paper_type: PaperType,
    content: dict[str, Any] | None = None,
    *,
    version: int = 1,
    stale: bool = False,
    paper_type_version: int | None = 1,
    prompt_version: str | None = "v1",
    tldr: str = "A tldr.",
) -> Summary:
    row = Summary(
        paper_id=paper.id,
        version=version,
        primary_type_id=paper_type.id,
        content=content
        if content is not None
        else {"problem": "p", "key_idea": "k", "contributions": ["c1", "c2"]},
        tldr=tldr,
        model="mistral/mistral-large-4",
        prompt_version=prompt_version,
        paper_type_version=paper_type_version,
        stale=stale,
    )
    db.add(row)
    await db.flush()
    return row


async def make_section(
    db: AsyncSession, paper: Paper, ordinal: int, kind: SectionKind = SectionKind.INTRO
) -> PaperSection:
    row = PaperSection(
        paper_id=paper.id, ordinal=ordinal, kind=kind, heading=f"{ordinal} Heading", text="text"
    )
    db.add(row)
    await db.flush()
    return row


async def make_citation(
    db: AsyncSession,
    citing: Paper,
    cited: Paper | None,
    *,
    contexts: Any = None,
    raw_reference: str | None = None,
    sources: list[str] | None = None,
) -> Citation:
    row = Citation(
        citing_id=citing.id,
        cited_id=cited.id if cited is not None else None,
        raw_reference=raw_reference,
        contexts=contexts if contexts is not None else {},
        sources=sources or ["s2"],
    )
    db.add(row)
    await db.flush()
    return row


async def make_citation_classification(
    db: AsyncSession,
    citation: Citation,
    citation_type: CitationType,
    *,
    source: ClassificationSource = ClassificationSource.LLM,
    confidence: float = 0.7,
    rationale: str = "why",
    stale: bool = False,
    citation_type_version: int | None = 1,
    prompt_version: str | None = "v1",
) -> CitationClassification:
    row = CitationClassification(
        citation_id=citation.id,
        citation_type_id=citation_type.id,
        confidence=confidence,
        rationale=rationale,
        source=source,
        stale=stale,
        citation_type_version=citation_type_version,
        prompt_version=prompt_version,
    )
    db.add(row)
    await db.flush()
    return row


async def make_queue_item(
    db: AsyncSession,
    paper: Paper,
    *,
    kind: QueueItemKind = QueueItemKind.PROCESS,
    state: QueueItemState = QueueItemState.QUEUED,
    current_step: StepName | None = None,
    priority: int = 0,
    steps: list[StepName] | None = None,
    start_step: StepName | None = None,
    enqueued_by: UUID | None = None,
) -> QueueItem:
    row = QueueItem(
        paper_id=paper.id,
        kind=kind,
        state=state,
        current_step=current_step,
        priority=priority,
        depth=paper.min_depth,
        steps=steps,
        start_step=start_step,
        enqueued_by=enqueued_by,
    )
    db.add(row)
    await db.flush()
    return row


async def make_artifact(
    db: AsyncSession, paper: Paper, kind: ArtifactKind, **kwargs: Any
) -> Artifact:
    row = Artifact(paper_id=paper.id, kind=kind, **kwargs)
    db.add(row)
    await db.flush()
    return row


async def make_prompt(
    db: AsyncSession, task: LlmTask, version: int = 1, active: bool = True
) -> PromptTemplate:
    row = PromptTemplate(
        task=task,
        version=version,
        system=f"system v{version}",
        user=f"user v{version}",
        active=active,
    )
    db.add(row)
    await db.flush()
    return row


async def make_llm_usage(
    db: AsyncSession,
    *,
    task: LlmTask = LlmTask.SUMMARIZE,
    model: str = "mistral/mistral-large-4",
    input_tokens: int = 1000,
    output_tokens: int = 100,
    cost_usd: float | None = 0.01,
    paper_id: UUID | None = None,
    cached: bool = False,
    created_at: datetime | None = None,
) -> LlmUsage:
    row = LlmUsage(
        task=task,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        cached=cached,
        paper_id=paper_id,
        created_at=created_at or datetime(2026, 11, 28, 12, 0, tzinfo=UTC),
    )
    db.add(row)
    await db.flush()
    return row


__all__ = [
    "DEFAULT_SCHEMA",
    "SourceName",
    "make_artifact",
    "make_citation",
    "make_citation_classification",
    "make_citation_type",
    "make_classification",
    "make_llm_usage",
    "make_paper",
    "make_paper_type",
    "make_prompt",
    "make_queue_item",
    "make_section",
    "make_summary",
]
