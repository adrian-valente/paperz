"""The model per LLM task (``SettingKey.LLM_MODELS`` in the runtime ``settings`` table; design
§12; T22).

The setting maps each :class:`~paperz.contracts.domain.LlmTask` to a LiteLLM model id
(sprint-2 default: ``mistral/mistral-large-4`` for every chat task, ``mistral/mistral-embed``
for ``embed``, seeded by migration 0007). Reads merge the stored value over
:data:`DEFAULT_MODELS` so a missing row or a missing task falls back to the default (same
pattern as ``paperz.pipeline.max_depth.exploration_max_depth``). Writes upsert the settings
row; the routes commit.
"""

import importlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL
from paperz.models.ops import Setting

#: Fallback model per task when the ``llm.models`` settings row (or one task in it) is missing.
DEFAULT_MODELS: dict[LlmTask, str] = {
    **{task: DEFAULT_LLM_MODEL for task in LlmTask if task is not LlmTask.EMBED},
    LlmTask.EMBED: DEFAULT_EMBED_MODEL,
}


async def get_llm_models(session: AsyncSession) -> dict[LlmTask, str]:
    """The effective model per task: the stored ``llm.models`` value merged over
    :data:`DEFAULT_MODELS`."""
    value = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LLM_MODELS))
    ).scalar_one_or_none()
    models = dict(DEFAULT_MODELS)
    if isinstance(value, dict):
        for task_key, model in value.items():
            try:
                task = LlmTask(task_key)
            except ValueError:
                continue  # unknown task label in an old row: ignore
            if isinstance(model, str):
                models[task] = model
    return models


async def set_llm_model(session: AsyncSession, task: LlmTask, model: str) -> dict[LlmTask, str]:
    """Set the model for one task (upsert of the ``llm.models`` settings row); returns the new
    effective mapping."""
    models = await get_llm_models(session)
    models[task] = model
    stored = {task.value: model for task, model in models.items()}
    row = await session.get(Setting, SettingKey.LLM_MODELS)
    if row is None:
        session.add(Setting(key=SettingKey.LLM_MODELS, value=stored))
    else:
        row.value = stored
    await session.flush()
    return models


async def get_llm_prices(session: AsyncSession) -> dict[str, dict[str, float]]:
    """The optional ``llm.prices`` settings value: ``{model: {"input_per_mtok": float,
    "output_per_mtok": float}}`` overrides for models missing from LiteLLM's price table."""
    value = (
        await session.execute(select(Setting.value).where(Setting.key == SettingKey.LLM_PRICES))
    ).scalar_one_or_none()
    if not isinstance(value, dict):
        return {}
    return {str(model): prices for model, prices in value.items() if isinstance(prices, dict)}


def litellm_knows_price(model: str) -> bool:
    """Whether LiteLLM's bundled price table (``litellm.model_cost``) has an input or output
    token price for ``model``. Any failure (LiteLLM internals changing) means "not known"."""
    try:
        import litellm

        entry = litellm.model_cost.get(model)
    except Exception:  # a price lookup must never break the route
        return False
    if not isinstance(entry, dict):
        return False
    return (
        entry.get("input_cost_per_token") is not None
        or entry.get("output_cost_per_token") is not None
    )


def model_price_warning(
    model: str, *, llm_prices: dict[str, dict[str, float]] | None = None
) -> str | None:
    """A warning for the ``PUT /admin/models/{task}`` response when the model has no known price.

    The check runs only when ``paperz.llm`` (T16's LiteLLM client) is importable — until then
    LiteLLM is not wired into this deployment and the warning is skipped. A model listed in the
    ``llm.prices`` settings override never warns."""
    try:
        importlib.import_module("paperz.llm")  # T16 lands the LiteLLM-backed client
    except ImportError:
        return None
    if llm_prices and model in llm_prices:
        return None
    if litellm_knows_price(model):
        return None
    return (
        f"LiteLLM's price table has no entry for model '{model}'; its llm_usage cost is recorded "
        "as null unless llm.prices sets a price for it"
    )
