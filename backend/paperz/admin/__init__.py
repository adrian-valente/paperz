"""Admin-side services: taxonomy/prompt versioning, stale marking, model-per-task settings, bulk
reprocess with its cost estimate, LLM and external-source usage aggregation, and the read-side
services the API routes use to render analysis outputs.

Mostly consumed by the API routes in ``paperz.api``; the pipeline, labels, search, graph and
review modules reuse a few of them (the model per task, reprocess enqueueing, primary types).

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
