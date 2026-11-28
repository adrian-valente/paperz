"""Runtime LLM settings from the ``settings`` table (design §4.6, §12; ``SettingKey.LLM_*``).

The model per task, the concurrency/rate limits and the price overrides are runtime settings, so
they are read from the database — never from the caller and never from env vars. The reader takes
an ``async_sessionmaker`` (not a session): the LLM client is long-lived in the worker and runs its
own short transaction per load, exactly like :class:`paperz.core.source_repos.PgRateLimitRepo`, so
it never joins a request's session. Loading is one small ``SELECT`` per LLM call, which is noise
next to the call itself, and it means a settings change applies without a restart.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL
from paperz.models.ops import Setting

__all__ = [
    "DEFAULT_EMBED_BATCH_SIZE",
    "DEFAULT_MAX_PARALLEL",
    "DEFAULT_REQUESTS_PER_S",
    "DbSettingsReader",
    "LlmRuntimeSettings",
    "ModelPrice",
    "SettingsReader",
]

#: ``llm.max_parallel`` fallback (design §12: a per-provider semaphore caps parallel LLM calls).
DEFAULT_MAX_PARALLEL = 4
#: ``llm.requests_per_s`` fallback. Mistral tiers differ; low tiers allow about 1 request/s.
DEFAULT_REQUESTS_PER_S = 1.0
#: Embedding batch size. There is no ``SettingKey`` for it yet (the frozen enum has only the four
#: ``llm.*`` keys), so it is a client constructor argument until a key is added — see the T16
#: HANDOFF "Requests".
DEFAULT_EMBED_BATCH_SIZE = 64


@dataclass(frozen=True)
class ModelPrice:
    """A ``llm.prices`` override: USD per million input / output tokens."""

    input_per_mtok: float
    output_per_mtok: float


@dataclass(frozen=True)
class LlmRuntimeSettings:
    """The LLM-relevant slice of the ``settings`` table, with defaults for missing rows."""

    models: Mapping[LlmTask, str] = field(default_factory=dict)
    """``SettingKey.LLM_MODELS``: ``{LlmTask value: LiteLLM model id}``."""
    max_parallel: int = DEFAULT_MAX_PARALLEL
    requests_per_s: float = DEFAULT_REQUESTS_PER_S
    prices: Mapping[str, ModelPrice] = field(default_factory=dict)
    """``SettingKey.LLM_PRICES``: ``{model: {"input_per_mtok", "output_per_mtok"}}`` overrides for
    models missing from LiteLLM's price table."""

    def model_for(self, task: LlmTask) -> str:
        """The LiteLLM model id for ``task``: the ``llm.models`` override when present, else the
        sprint-2 default (``mistral-large-4`` for every chat task, ``mistral-embed`` for embed)."""
        default = DEFAULT_EMBED_MODEL if task is LlmTask.EMBED else DEFAULT_LLM_MODEL
        return self.models.get(task, default)


class SettingsReader(Protocol):
    """Anything that can produce the current :class:`LlmRuntimeSettings`."""

    async def load(self) -> LlmRuntimeSettings: ...


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if result > 0 else default


def _parse_models(value: Any) -> dict[LlmTask, str]:
    """``{"summarize": "mistral/..."}`` -> ``{LlmTask.SUMMARIZE: "mistral/..."}``; unknown task
    keys and non-string models are ignored (a bad row must not break the worker)."""
    if not isinstance(value, Mapping):
        return {}
    models: dict[LlmTask, str] = {}
    for key, model in value.items():
        try:
            task = LlmTask(str(key))
        except ValueError:
            continue
        if isinstance(model, str) and model:
            models[task] = model
    return models


def _parse_prices(value: Any) -> dict[str, ModelPrice]:
    if not isinstance(value, Mapping):
        return {}
    prices: dict[str, ModelPrice] = {}
    for model, entry in value.items():
        if not isinstance(model, str) or not isinstance(entry, Mapping):
            continue
        try:
            prices[model] = ModelPrice(
                input_per_mtok=float(entry["input_per_mtok"]),
                output_per_mtok=float(entry["output_per_mtok"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
    return prices


class DbSettingsReader:
    """Reads the ``SettingKey.LLM_*`` rows through ``sessionmaker.begin()`` — one short committed
    transaction per :meth:`load`, so the worker's long-lived client never holds a request session
    and a settings change is picked up on the next call."""

    KEYS = (
        SettingKey.LLM_MODELS,
        SettingKey.LLM_MAX_PARALLEL,
        SettingKey.LLM_REQUESTS_PER_S,
        SettingKey.LLM_PRICES,
    )

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def load(self) -> LlmRuntimeSettings:
        async with self._sessionmaker.begin() as session:
            rows = (
                await session.execute(
                    select(Setting.key, Setting.value).where(Setting.key.in_(self.KEYS))
                )
            ).all()
        values = {row.key: row.value for row in rows}
        return LlmRuntimeSettings(
            models=_parse_models(values.get(SettingKey.LLM_MODELS)),
            max_parallel=_as_int(values.get(SettingKey.LLM_MAX_PARALLEL), DEFAULT_MAX_PARALLEL),
            requests_per_s=_as_float(
                values.get(SettingKey.LLM_REQUESTS_PER_S), DEFAULT_REQUESTS_PER_S
            ),
            prices=_parse_prices(values.get(SettingKey.LLM_PRICES)),
        )
