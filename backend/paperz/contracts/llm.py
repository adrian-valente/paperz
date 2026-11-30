"""LLM contract (design §6.5, §12; planning/2026-11-28-sprint-2.md).

Producers: T16 (``LlmClient`` over LiteLLM, Postgres ``LlmCacheRepo``/``UsageRecorder``,
``PromptRepo``), T17 (default prompt templates and output models).
Consumers: T21a/T21b (analysis sub-steps), T17's eval harness, T22 (cost estimates).

Rules:
- Every call is **structured**: the caller passes a Pydantic output model; the client sends its
  JSON schema as the response format, validates the answer, and retries once with the
  validation error before raising ``LlmError``.
- The model comes from ``SettingKey.LLM_MODELS[task]`` (default ``DEFAULT_LLM_MODEL``), never
  from the caller, so models are changed in settings only.
- Results are cached by ``(task, model, prompt_version, input_hash)``; a cache hit returns
  ``usage.cached = True`` and costs nothing.
- Every call (cache hits included) is recorded through ``UsageRecorder``.
- Tests never call a real provider: use ``paperz.contracts.fakes.FakeLlmClient``.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from paperz.contracts.domain import LlmTask
from paperz.contracts.errors import ServiceUnavailable

DEFAULT_LLM_MODEL = "mistral/mistral-large-4"
"""LiteLLM id used for every chat task unless ``llm.models`` says otherwise (sprint-2 decision;
LiteLLM's price table has it with response-schema support)."""

DEFAULT_EMBED_MODEL = "mistral/mistral-embed"
EMBEDDING_DIM = 1024
"""Dimension of ``mistral-embed`` vectors and of the ``vector(...)`` columns. Changing the
embedding model to another dimension needs a migration and a re-embed."""


class LlmMessage(TypedDict):
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class LlmUsage:
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    """``None`` when the model has no known price (neither LiteLLM nor ``llm.prices``)."""
    cached: bool = False


@dataclass(frozen=True)
class LlmResult[OutputT: BaseModel]:
    output: OutputT
    usage: LlmUsage


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    """Same order as the input texts; each of length ``EMBEDDING_DIM``."""
    usage: LlmUsage


class LlmError(Exception):
    """Permanent failure of one call: the output failed validation twice, the request was
    rejected (400), or the context was too long. Not retried by the runner as a transient
    error; the step decides (usually: let it fail the item with this message)."""


class LlmUnavailable(ServiceUnavailable):
    """The provider is rate limiting or down after retries: the step defers (no attempt
    consumed), like ``SourceUnavailable``."""

    def __init__(self, retry_after_s: float, message: str = "") -> None:
        super().__init__(message or f"llm provider unavailable, retry after {retry_after_s:.0f}s")
        self.retry_after_s = retry_after_s


class LlmClient(Protocol):
    async def complete_structured[OutputT: BaseModel](
        self,
        *,
        task: LlmTask,
        messages: Sequence[LlmMessage],
        output_model: type[OutputT],
        prompt_version: str,
        paper_id: UUID | None = None,
        label_id: UUID | None = None,
    ) -> LlmResult[OutputT]:
        """One structured call. ``prompt_version`` identifies the template and taxonomy
        versions that produced ``messages`` (stored with the output, part of the cache key).
        ``paper_id`` / ``label_id`` only attribute the ``llm_usage`` row (sprint 3: review-page
        calls set ``label_id``); they are not part of the cache key."""
        ...

    async def embed(self, texts: Sequence[str], *, paper_id: UUID | None = None) -> EmbeddingResult:
        """Embeds ``texts`` with the ``embed`` task's model (batched inside)."""
        ...


class PromptTemplate(BaseModel):
    """An active ``prompt_templates`` row. ``system`` and ``user`` are Jinja2 templates rendered
    with the task's variables (taxonomy rows, paper text, ...)."""

    model_config = ConfigDict(frozen=True)

    task: LlmTask
    version: int
    system: str
    user: str


class PromptRepo(Protocol):
    async def active(self, task: LlmTask) -> PromptTemplate: ...


class LlmCacheRepo(Protocol):
    async def get(self, key: str) -> dict[str, object] | None:
        """Cached validated output (``model_dump(mode="json")``) for a cache key."""
        ...

    async def set(self, key: str, output: dict[str, object], usage: LlmUsage) -> None: ...


class UsageRecorder(Protocol):
    async def record(
        self,
        *,
        task: LlmTask,
        usage: LlmUsage,
        paper_id: UUID | None = None,
        label_id: UUID | None = None,
    ) -> None:
        """Writes one ``llm_usage`` row (design §4.6)."""
        ...
