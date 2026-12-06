"""API schemas for the sprint-2 parsing and analysis outputs of a paper (design §4.2-§4.4,
§6.4-§6.5; planning/2026-11-28-sprint-2.md T19).

These are the paper-detail additions of the T19 contract: ``classification``, ``summary``,
``sections``, ``analysis_status`` and the grouped artifacts live on
:class:`~paperz.schemas.papers.PaperDetail`. T22 implements the routes that fill them; until
then they are returned with their defaults (``None`` / empty / ``not_started``).

Human overrides (design §3): a human-set paper type is never overwritten by reprocessing. The
API exposes the effective classification (``source == human`` when overridden) plus the stored
LLM answer as ``llm_suggestion``, so the UI can show "LLM suggests X".

U2: ``PaperClassificationOut.basis`` says what the effective classification was computed from —
``abstract`` for papers parked as ``needs_pdf`` (no PDF; classified from title + abstract),
``full_text`` otherwise — so the paper page can show a "from abstract" hint next to the type
badge.
"""

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import ClassificationSource, SectionKind
from paperz.contracts.pipeline import StepName


class ClassificationBasis(StrEnum):
    """What a paper-type classification was computed from (U2 follow-up round).

    - ``full_text``: the parsed full text (sections) — the normal ``analyze`` path;
    - ``abstract``: title + abstract only, for papers parked as ``needs_pdf`` with no PDF. The
      basis is encoded as a ``|basis=abstract`` part of the stored composite ``prompt_version``
      (see :mod:`paperz.pipeline.steps.analyze.currency`), so no schema migration is needed and
      the currency rule can tell the two apart.
    """

    FULL_TEXT = "full_text"
    ABSTRACT = "abstract"


class AnalysisStatus(StrEnum):
    """Lifecycle of a paper's analysis outputs (T19 contract; T22 computes it).

    - ``not_started``: no analysis output exists yet;
    - ``running``: an ``analyze`` step is in flight (also surfaced live as the
      ``analysis.substep`` SSE event, ``contracts.events.AnalysisProgress``);
    - ``done``: all sub-steps current (not stale);
    - ``stale``: outputs exist but a taxonomy/prompt/model version changed since;
    - ``failed``: the last ``analyze`` run failed terminally.
    """

    NOT_STARTED = "not_started"
    RUNNING = "running"
    DONE = "done"
    STALE = "stale"
    FAILED = "failed"


class TypeRef(BaseModel):
    """A reference to a taxonomy row (``paper_types`` / ``citation_types``): the stable ``key``
    plus the display ``name`` of the version the output was produced with."""

    key: str
    name: str | None = None


class TypeSuggestion(BaseModel):
    """The stored LLM classification of a paper, shown next to a human override."""

    primary: TypeRef
    secondary: list[TypeRef] = Field(default_factory=list)


class PaperClassificationOut(BaseModel):
    """The paper's effective classification (``paper_classifications``, design §4.4).

    ``source`` says who set the effective value: ``human`` when the user overrode the type (then
    ``llm_suggestion`` carries the LLM's answer, never overwritten), ``llm`` otherwise.
    ``stale`` is true when the taxonomy/prompt/model version changed since the row was written.
    """

    primary: TypeRef
    secondary: list[TypeRef] = Field(default_factory=list)
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str | None = None
    source: ClassificationSource
    stale: bool = False
    basis: ClassificationBasis | None = None
    """What the effective classification was computed from (U2): ``abstract`` when the paper has
    no PDF and the type was classified from the title + abstract, ``full_text`` when parsed text
    was used, ``None`` for human overrides (a human choice has no LLM basis)."""
    llm_suggestion: TypeSuggestion | None = None
    """Set when ``source == human``: what the LLM last classified the paper as."""
    model: str | None = None
    prompt_version: int | None = None
    updated_at: datetime | None = None


class SummaryFieldOut(BaseModel):
    """One field of a type-directed summary: the ordered field definition from the primary
    type's ``summary_schema`` (``label``/``description`` from the schema's ``title`` /
    ``description``) plus the paper's value for it."""

    key: str
    label: str
    description: str | None = None
    type: str = "string"
    """JSON-schema type of the field in ``summary_schema`` (``string``, ``array``, ...)."""
    value: str | None = None
    """The rendered value from ``summaries.content[key]``; ``None`` when not reported."""


class SummaryOut(BaseModel):
    """The paper's type-directed summary (``summaries``, design §4.4): ``fields`` follow the
    primary type's schema order (plus the secondary types' ``secondary_fields``)."""

    type_key: str
    """Primary type the summary was generated for."""
    type_version: int
    """Version of that ``paper_types`` row when the summary was written."""
    fields: list[SummaryFieldOut] = Field(default_factory=list)
    tldr: str | None = None
    contributions: list[str] = Field(default_factory=list)
    model: str | None = None
    prompt_version: int | None = None
    version: int = 1
    """``summaries.version``: bumped on every re-summarize."""
    stale: bool = False
    created_at: datetime | None = None


class AnalysisOutputName(StrEnum):
    """The per-output analysis outputs of a paper (PP): one per ``analyze`` sub-step."""

    TYPE = "type"
    """The paper-type classification (``classify_type``)."""
    SUMMARY = "summary"
    """The type-directed summary (``summarize``)."""
    LABELS = "labels"
    """The paper's labels in every active label pool (``label``, sprint 3)."""
    REFERENCE_CHECKS = "reference_checks"
    """The ambiguous reference checks decided by the LLM (``check_references``, R6)."""
    CITATION_TYPES = "citation_types"
    """The outgoing citations' types (``classify_citations``)."""
    ARTIFACTS = "artifacts"
    """The extracted dataset/code artifacts (``extract_artifacts``)."""
    EMBEDDINGS = "embeddings"
    """The paper and chunk embeddings (``embed``)."""


class AnalysisOutputChange(StrEnum):
    """Which input of an analysis output changed since the output was written."""

    MISSING = "missing"
    """The output (or part of it) has not been generated yet."""
    PROMPT = "prompt"
    """The task's prompt-template version moved."""
    TAXONOMY = "taxonomy"
    """A taxonomy row version moved, or a taxonomy key was deactivated."""
    MODEL = "model"
    """The model configured for the task moved."""
    INPUTS = "inputs"
    """An input-driven output's inputs moved (new artifact candidates, a newer summary behind
    the embedding, a newer classification behind the summary)."""


class AnalysisOutputOut(BaseModel):
    """One of a paper's analysis outputs with its per-output staleness (PP polish round): computed
    with the same rules the ``analyze`` sub-steps use for ``is_current`` (see
    :func:`paperz.pipeline.steps.analyze.common.analysis_output_staleness`), so a marker here is
    exactly what a re-run of the ``analyze`` step would redo — current outputs are skipped
    automatically."""

    name: AnalysisOutputName
    exists: bool
    """Whether the output has been generated at all (a missing output is not "stale")."""
    stale: bool
    """True when the output exists but is out of date (``exists`` and not current)."""
    changed: list[AnalysisOutputChange] = Field(default_factory=list)
    """Which inputs changed since the output was written."""
    reason: str | None = None
    """Human-readable explanation of ``changed``, e.g. ``"prompt v1 → v2"``."""


class SectionOut(BaseModel):
    """One row of the paper's section outline (``paper_sections``, design §4.2), in document
    order. The full text is not exposed; the outline is what the paper page renders."""

    ordinal: int
    kind: SectionKind
    heading: str | None = None
    page_from: int | None = None
    page_to: int | None = None


class ReprocessRequest(BaseModel):
    """``POST /papers/{id}/reprocess`` body (design §11): which pipeline steps to re-run.

    ``steps = None`` means all steps. The reprocess goes through ``queue_items`` (kind
    ``reprocess``, priority 80) so the one-paper-at-a-time rule holds (design §6.7); human
    overrides are never overwritten.
    """

    steps: list[StepName] | None = None
    substeps: list[AnalysisSubstepName] | None = None
    """Sprint 3 (T30 contract): restrict the ``analyze`` step to these sub-steps (e.g.
    ``["label"]`` for the labelling backfill, which must not re-run the other, possibly stale,
    sub-steps). ``None`` = all sub-steps of ``analyze``. Only meaningful together with
    ``steps=["analyze"]`` (or ``steps=None``); T33/T32 implement it via
    ``queue_items.analysis_substeps``."""
