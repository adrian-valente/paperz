"""API schemas for the sprint-2 admin endpoints: versioned taxonomies (paper types, citation
types), prompt templates, the model per LLM task, bulk reprocess with its cost estimate, and
the LLM usage dashboard (design §4.3-§4.4, §6.7, §9.1, §12; planning/2026-11-28-sprint-2.md T19).

Versioning rule (design §12): taxonomies and prompts are never edited in place — saving
creates ``version + 1`` and activating a version marks the dependent outputs (classifications,
summaries) stale. T22 implements the routes; T19 ships the contract.
"""

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.contracts.domain import LlmTask
from paperz.contracts.pipeline import StepName

# --------------------------------------------------------------------------- taxonomies
# ---------------------------------------------------------------------------


class PaperTypeOut(BaseModel):
    """One ``paper_types`` row (design §4.4). ``summary_schema`` is the JSON schema the
    type-directed summary follows; ``secondary_fields`` are the extra fields included when this
    type is a secondary type of a paper."""

    id: UUID
    key: str
    name: str
    description: str | None = None
    summary_schema: dict[str, Any] = Field(default_factory=dict)
    summary_instructions: str | None = None
    secondary_fields: list[str] = Field(default_factory=list)
    active: bool
    version: int
    created_at: datetime


class PaperTypeUpdate(BaseModel):
    """``PUT /admin/taxonomy/paper-types/{key}`` body. Every field is optional; a save creates
    ``version + 1`` of the type (creating the key at version 1 when unknown) and marks dependent
    outputs stale. T22 implements it."""

    name: str | None = None
    description: str | None = None
    summary_schema: dict[str, Any] | None = None
    summary_instructions: str | None = None
    secondary_fields: list[str] | None = None


class PaperTypeListResponse(BaseModel):
    items: list[PaperTypeOut]
    """The active version of every paper type, ordered by key."""


class CitationTypeOut(BaseModel):
    """One ``citation_types`` row (design §4.3): why a paper cites another."""

    id: UUID
    key: str
    name: str
    description: str | None = None
    prompt_hint: str | None = None
    active: bool
    version: int
    created_at: datetime


class CitationTypeUpdate(BaseModel):
    """``PUT /admin/taxonomy/citation-types/{key}`` body; creates ``version + 1`` like paper
    types."""

    name: str | None = None
    description: str | None = None
    prompt_hint: str | None = None


class CitationTypeListResponse(BaseModel):
    items: list[CitationTypeOut]
    """The active version of every citation type, ordered by key."""


class ActivateVersionRequest(BaseModel):
    """``POST /admin/taxonomy/.../activate`` body: make this version the active one (all other
    versions of the key become inactive)."""

    version: int = Field(ge=1)


# --------------------------------------------------------------------------- prompt templates
# ---------------------------------------------------------------------------


class PromptTemplateOut(BaseModel):
    """One ``prompt_templates`` row (design §4.6/§12), as in ``contracts.llm.PromptTemplate``
    plus the admin fields. ``system`` and ``user`` are Jinja2 templates."""

    task: LlmTask
    version: int
    system: str
    user: str
    active: bool
    created_at: datetime


class PromptTemplateListResponse(BaseModel):
    items: list[PromptTemplateOut]
    """The active template of every task that has one."""


class PromptVersionListResponse(BaseModel):
    items: list[PromptTemplateOut]
    """All versions of one task's template, newest first."""


class PromptTemplateUpdate(BaseModel):
    """``PUT /admin/prompts/{task}`` body: creates ``version + 1`` of the task's template and
    marks outputs produced with older versions stale."""

    system: str = Field(min_length=1)
    user: str = Field(min_length=1)


# --------------------------------------------------------------------------- models per task
# ---------------------------------------------------------------------------


class LlmModelsOut(BaseModel):
    """``GET /admin/models``: the ``llm.models`` settings value — the LiteLLM model id per task
    (sprint-2 default: ``mistral/mistral-large-4`` for every chat task, ``mistral/mistral-embed``
    for ``embed``)."""

    models: dict[LlmTask, str]


class ModelUpdate(BaseModel):
    """``PUT /admin/models/{task}`` body."""

    model: str = Field(
        min_length=1, max_length=200, description="LiteLLM model id, e.g. mistral/mistral-large-4"
    )


class ModelOut(BaseModel):
    task: LlmTask
    model: str
    warning: str | None = None
    """T22 (additive to the T19 contract): set when LiteLLM's price table has no entry for the
    model (and ``llm.prices`` does not override it), so its ``llm_usage`` cost is recorded as
    null. Only computed when ``paperz.llm`` (T16) is importable; otherwise ``None``."""


# --------------------------------------------------------------------------- bulk reprocess
# ---------------------------------------------------------------------------


class ReprocessFilter(StrEnum):
    """Which papers a bulk reprocess covers (``POST /admin/reprocess{,/estimate}``)."""

    STALE = "stale"
    """Papers whose analysis outputs are marked stale (taxonomy/prompt/model changed)."""
    NEVER_ANALYZED = "never_analyzed"
    """Papers that have a PDF but no analysis output yet."""
    ALL = "all"
    """Every paper with a PDF."""


class BulkReprocessRequest(BaseModel):
    """``POST /admin/reprocess`` and ``POST /admin/reprocess/estimate`` body."""

    filter: ReprocessFilter = ReprocessFilter.STALE
    steps: list[StepName] | None = None
    """Subset of pipeline steps to re-run; ``None`` = all steps."""


class ReprocessEstimate(BaseModel):
    """``POST /admin/reprocess/estimate`` response (design §6.7 "roughly what it will cost"):
    shown in the admin UI before the bulk reprocess starts."""

    papers: int = Field(ge=0)
    """How many papers the filter matches."""
    estimated_cost_usd: float | None = None
    """``None`` when no cost data exists yet and no fallback applies."""
    basis: str
    """How the estimate was computed, e.g. ``"12 pending x 0.07 USD median cost per analyzed
    paper (n=34 analyzed papers in llm_usage)"`` or ``"fallback constant: no analyzed papers
    yet"``."""


class BulkReprocessResponse(BaseModel):
    """``POST /admin/reprocess`` response: the papers were enqueued as ``reprocess`` queue
    items (priority 80), so the one-paper-at-a-time rule holds (design §6.7)."""

    enqueued: int = Field(ge=0)
    filter: ReprocessFilter


# --------------------------------------------------------------------------- usage dashboard
# ---------------------------------------------------------------------------


class UsageGroupBy(StrEnum):
    TASK = "task"
    MODEL = "model"
    DAY = "day"


class UsageBucket(BaseModel):
    """One aggregated ``llm_usage`` bucket. ``key`` is the task value, the model id, or the ISO
    date (``YYYY-MM-DD``) of the bucket, depending on ``group_by``."""

    key: str
    calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost_usd: float | None = None
    """``None`` when the model has no known price."""


class UsageTotals(BaseModel):
    calls: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost_usd: float | None = None


class UsageResponse(BaseModel):
    """``GET /admin/usage?group_by=task|model|day&from=&to=`` (design §12): calls, tokens and
    cost aggregated from ``llm_usage``."""

    model_config = ConfigDict(populate_by_name=True)

    group_by: UsageGroupBy
    from_: datetime | None = Field(default=None, alias="from")
    """Inclusive lower bound on ``llm_usage.created_at``."""
    to: datetime | None = None
    """Exclusive upper bound on ``llm_usage.created_at``."""
    buckets: list[UsageBucket]
    totals: UsageTotals
