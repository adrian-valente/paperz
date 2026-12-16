"""Shipped default taxonomies, prompt templates and their seed (design §4.3, §4.4, §6.5, §12).

- :data:`DEFAULT_PAPER_TYPES` / :data:`DEFAULT_CITATION_TYPES` — the active rows of
  ``paper_types`` / ``citation_types`` (design §6.5 tables, plus the ``experiment`` type), with
  borderline decision rules in the descriptions and per-field descriptions in the summary schemas.
  :data:`DEFAULT_PAPER_TYPES_V1` is the original six-row version-1 seed of migration 0008.
- :data:`DEFAULT_PROMPT_TEMPLATES` — one version-1 active ``prompt_templates`` row per chat task
  (the 0008 seed), rendered (shipped rows and DB rows alike) by
  :func:`paperz.llm.prompts.render_prompt`. :data:`DEFAULT_TEMPLATE_UPGRADES` holds the higher
  template versions later migrations add on top (``classify_type`` v2).
  :data:`LABEL_TEMPLATES` / :data:`REVIEW_TEMPLATES` hold the version-1 rows of
  the five label/review tasks seeded by migration ``0013``;
  :data:`ALL_DEFAULT_TEMPLATES` / :data:`ALL_DEFAULT_TEMPLATES_BY_TASK` cover all of them.
  Each new task also ships a typed render input + render helpers (e.g.
  :class:`LabelPaperInput`, :func:`render_label_paper`) — the variable contract for the
  label/review sub-steps.
- :func:`default_seed_rows` / :func:`label_review_seed_rows` / :func:`ensure_defaults` — the
  version-1 rows for migrations ``0008`` and ``0013`` and for tests/fixtures.
- :func:`merged_summary_schema` — the effective summary schema of a paper (primary type's schema
  plus the secondary types' ``secondary_fields``), used by the summarize sub-step and the eval
  harness.
"""

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import PromptTemplate
from paperz.llm.defaults.chat import CHAT_TEMPLATES
from paperz.llm.defaults.citation_types import (
    CITATION_TYPES_BY_KEY,
    DEFAULT_CITATION_TYPES,
    CitationTypeDefault,
)
from paperz.llm.defaults.labels import (
    ACTIVE_LABEL_TEMPLATES,
    LABEL_DEDUP_TEMPLATE,
    LABEL_PAPER_TEMPLATE,
    LABEL_PAPER_TEMPLATE_V2,
    LABEL_TEMPLATES,
    DedupLabelView,
    LabelCandidate,
    LabelDedupInput,
    LabelledPaperView,
    LabelPaperInput,
    load_and_render_label_dedup,
    load_and_render_label_paper,
    render_label_dedup,
    render_label_paper,
)
from paperz.llm.defaults.paper_types import (
    DEFAULT_PAPER_TYPES,
    DEFAULT_PAPER_TYPES_V1,
    EXPERIMENT,
    PAPER_TYPES_BY_KEY,
    PaperTypeDefault,
    merged_summary_schema,
)
from paperz.llm.defaults.references import (
    CHECK_REFERENCES_TEMPLATE,
    REFERENCE_TEMPLATES,
    CheckReferencesInput,
    CheckReferencesItem,
    ReferenceView,
    load_and_render_check_references,
    render_check_references,
)
from paperz.llm.defaults.reviews import (
    REVIEW_NOTES_TEMPLATE,
    REVIEW_REBUILD_TEMPLATE,
    REVIEW_TEMPLATES,
    REVIEW_UPDATE_TEMPLATE,
    ClusterNotes,
    ReviewEdgeView,
    ReviewNotesInput,
    ReviewPaperView,
    ReviewRebuildInput,
    ReviewUpdateInput,
    load_and_render_review_notes,
    load_and_render_review_rebuild,
    load_and_render_review_update,
    render_review_notes,
    render_review_rebuild,
    render_review_update,
)
from paperz.llm.defaults.seed import (
    LABEL_REVIEW_TEMPLATES,
    LLM_TASK_ENUM,
    REFERENCE_SEED_TEMPLATES,
    SeedRows,
    citation_types_table,
    default_seed_rows,
    ensure_defaults,
    label_review_seed_rows,
    paper_type_row,
    paper_types_table,
    prompt_template_row,
    prompt_templates_table,
)
from paperz.llm.defaults.templates import (
    CLASSIFY_TYPE_TEMPLATE_V2,
    DEFAULT_PROMPT_TEMPLATES,
    DEFAULT_TEMPLATE_UPGRADES,
    DEFAULT_TEMPLATES_BY_TASK,
)

ALL_DEFAULT_TEMPLATES: tuple[PromptTemplate, ...] = (
    DEFAULT_PROMPT_TEMPLATES
    + ACTIVE_LABEL_TEMPLATES
    + REVIEW_TEMPLATES
    + REFERENCE_TEMPLATES
    + CHAT_TEMPLATES
)
"""All shipped chat-task templates at their active versions (0008's five, the label tasks at
their active versions since 0022, the review tasks of 0013, 0018's one, sprint 7's ``chat``)."""

ALL_DEFAULT_TEMPLATES_BY_TASK: dict[LlmTask, PromptTemplate] = {
    t.task: t for t in ALL_DEFAULT_TEMPLATES
}
"""Like :data:`DEFAULT_TEMPLATES_BY_TASK`, but including the label/review tasks
(``check_references`` ships at version 2)."""

__all__ = [
    "ACTIVE_LABEL_TEMPLATES",
    "ALL_DEFAULT_TEMPLATES",
    "ALL_DEFAULT_TEMPLATES_BY_TASK",
    "CHAT_TEMPLATES",
    "CHECK_REFERENCES_TEMPLATE",
    "CITATION_TYPES_BY_KEY",
    "CLASSIFY_TYPE_TEMPLATE_V2",
    "DEFAULT_CITATION_TYPES",
    "DEFAULT_PAPER_TYPES",
    "DEFAULT_PAPER_TYPES_V1",
    "DEFAULT_PROMPT_TEMPLATES",
    "DEFAULT_TEMPLATES_BY_TASK",
    "DEFAULT_TEMPLATE_UPGRADES",
    "EXPERIMENT",
    "LABEL_DEDUP_TEMPLATE",
    "LABEL_PAPER_TEMPLATE",
    "LABEL_PAPER_TEMPLATE_V2",
    "LABEL_REVIEW_TEMPLATES",
    "LABEL_TEMPLATES",
    "LLM_TASK_ENUM",
    "PAPER_TYPES_BY_KEY",
    "REFERENCE_SEED_TEMPLATES",
    "REFERENCE_TEMPLATES",
    "REVIEW_NOTES_TEMPLATE",
    "REVIEW_REBUILD_TEMPLATE",
    "REVIEW_TEMPLATES",
    "REVIEW_UPDATE_TEMPLATE",
    "CheckReferencesInput",
    "CheckReferencesItem",
    "CitationTypeDefault",
    "ClusterNotes",
    "DedupLabelView",
    "LabelCandidate",
    "LabelDedupInput",
    "LabelPaperInput",
    "LabelledPaperView",
    "PaperTypeDefault",
    "ReferenceView",
    "ReviewEdgeView",
    "ReviewNotesInput",
    "ReviewPaperView",
    "ReviewRebuildInput",
    "ReviewUpdateInput",
    "SeedRows",
    "citation_types_table",
    "default_seed_rows",
    "ensure_defaults",
    "label_review_seed_rows",
    "load_and_render_check_references",
    "load_and_render_label_dedup",
    "load_and_render_label_paper",
    "load_and_render_review_notes",
    "load_and_render_review_rebuild",
    "load_and_render_review_update",
    "merged_summary_schema",
    "paper_type_row",
    "paper_types_table",
    "prompt_template_row",
    "prompt_templates_table",
    "render_check_references",
    "render_label_dedup",
    "render_label_paper",
    "render_review_notes",
    "render_review_rebuild",
    "render_review_update",
]
