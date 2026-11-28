"""Admin-side services for sprint 2 (planning/2026-11-28-sprint-2.md T22): taxonomy/prompt
versioning, stale marking, model-per-task settings, bulk reprocess with its cost estimate, LLM
usage aggregation, and the read-side services the API routes use to render analysis outputs.

Producers of the underlying tables: T14 (schema 0007), T16 (LLM client), T17 (seeded taxonomies
and prompts, migration 0008), T21a/T21b (analysis outputs). Consumers: the API routes in
``paperz.api`` (T22), T21a (reuses :mod:`paperz.admin.staleness`), T25 (admin UI).

All functions take the caller's ``AsyncSession`` and run inside the caller's transaction; the
routes commit.
"""

from paperz.admin import outputs, reprocess, staleness, taxonomy, usage
from paperz.admin.models import get_llm_models, model_price_warning, set_llm_model

__all__ = [
    "get_llm_models",
    "model_price_warning",
    "outputs",
    "reprocess",
    "set_llm_model",
    "staleness",
    "taxonomy",
    "usage",
]
