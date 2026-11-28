"""Per-call cost in USD (design §12: cost uses LiteLLM's price table; ``llm.prices`` overrides).

``llm.prices`` (``SettingKey.LLM_PRICES``) wins when present — it exists for models LiteLLM's
bundled map does not know. Otherwise ``litellm.cost_per_token`` prices from the bundled map
(``LITELLM_LOCAL_MODEL_COST_MAP=True``, set in :mod:`paperz.llm`, means it never fetches the map
at runtime). Unknown models raise inside LiteLLM (``ModelNotMappedError``), which maps to
``None``: "no known price", never a guessed number.
"""

from collections.abc import Mapping
from typing import Literal

import litellm

from paperz.llm.settings import ModelPrice

__all__ = ["cost_usd"]

CallType = Literal["completion", "embedding"]


def cost_usd(
    *,
    model: str,
    input_tokens: int,
    output_tokens: int,
    prices: Mapping[str, ModelPrice],
    call_type: CallType = "completion",
) -> float | None:
    """USD cost of one call, or ``None`` when the model has no known price (neither LiteLLM nor
    ``llm.prices``)."""
    override = prices.get(model)
    if override is not None:
        return (
            input_tokens / 1_000_000 * override.input_per_mtok
            + output_tokens / 1_000_000 * override.output_per_mtok
        )
    try:
        prompt_cost, completion_cost = litellm.cost_per_token(
            model=model,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            call_type=call_type,
        )
    except Exception:
        # ModelNotMappedError and friends: unknown model, no price.
        return None
    if prompt_cost is None or completion_cost is None:
        return None
    return float(prompt_cost) + float(completion_cost)
