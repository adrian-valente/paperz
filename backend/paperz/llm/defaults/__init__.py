"""Shipped default taxonomies, prompt templates and their seed (design §4.3, §4.4, §6.5, §12; T17,
extended by P1).

- :data:`DEFAULT_PAPER_TYPES` / :data:`DEFAULT_CITATION_TYPES` — the active rows of
  ``paper_types`` / ``citation_types`` (design §6.5 tables, plus P1's ``experiment`` type), with
  borderline decision rules in the descriptions and per-field descriptions in the summary schemas.
  :data:`DEFAULT_PAPER_TYPES_V1` is the original six-row version-1 seed of migration 0008.
- :data:`DEFAULT_PROMPT_TEMPLATES` — one version-1 active ``prompt_templates`` row per chat task
  (the 0008 seed), rendered (shipped rows and DB rows alike) by
  :func:`paperz.llm.prompts.render_prompt`. :data:`DEFAULT_TEMPLATE_UPGRADES` holds the higher
  template versions later migrations add on top (P1's ``classify_type`` v2).
- :func:`default_seed_rows` / :func:`ensure_defaults` — the version-1 rows for migration
  ``0008_T17_seed_defaults`` and for tests/fixtures.
- :func:`merged_summary_schema` — the effective summary schema of a paper (primary type's schema
  plus the secondary types' ``secondary_fields``), used by T21a and the eval harness.
"""

from paperz.llm.defaults.citation_types import (
    CITATION_TYPES_BY_KEY,
    DEFAULT_CITATION_TYPES,
    CitationTypeDefault,
)
from paperz.llm.defaults.paper_types import (
    DEFAULT_PAPER_TYPES,
    DEFAULT_PAPER_TYPES_V1,
    EXPERIMENT,
    PAPER_TYPES_BY_KEY,
    PaperTypeDefault,
    merged_summary_schema,
)
from paperz.llm.defaults.seed import (
    LLM_TASK_ENUM,
    SeedRows,
    citation_types_table,
    default_seed_rows,
    ensure_defaults,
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

__all__ = [
    "CITATION_TYPES_BY_KEY",
    "CLASSIFY_TYPE_TEMPLATE_V2",
    "DEFAULT_CITATION_TYPES",
    "DEFAULT_PAPER_TYPES",
    "DEFAULT_PAPER_TYPES_V1",
    "DEFAULT_PROMPT_TEMPLATES",
    "DEFAULT_TEMPLATES_BY_TASK",
    "DEFAULT_TEMPLATE_UPGRADES",
    "EXPERIMENT",
    "LLM_TASK_ENUM",
    "PAPER_TYPES_BY_KEY",
    "CitationTypeDefault",
    "PaperTypeDefault",
    "SeedRows",
    "citation_types_table",
    "default_seed_rows",
    "ensure_defaults",
    "merged_summary_schema",
    "paper_type_row",
    "paper_types_table",
    "prompt_template_row",
    "prompt_templates_table",
]
