"""LLM contract (design §6.5, §12).

Producers: :mod:`paperz.llm` (``LlmClient`` over LiteLLM, Postgres ``LlmCacheRepo`` /
``UsageRecorder`` / ``PromptRepo``, default prompt templates) and ``paperz.schemas.llm_outputs*``
(output models).
Consumers: the analysis sub-steps, the review engine, the eval harness and cost estimates.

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

Chat (sprint 7) adds **one streamed call with tool calls** on :class:`ChatLlmClient`
(``stream_chat``): it is never cached, it yields text deltas, complete tool-call requests and a
final :class:`StreamEnd` with the usage, and it records that usage even when the caller stops
reading (cancellation). Retries happen only before the first event is yielded.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from paperz.contracts.domain import LlmTask
from paperz.contracts.errors import ServiceUnavailable

DEFAULT_LLM_MODEL = "mistral/mistral-large-4"
"""LiteLLM id used for every chat task unless ``llm.models`` says otherwise (LiteLLM's price
table has it with response-schema support)."""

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
        ``paper_id`` / ``label_id`` only attribute the ``llm_usage`` row (review-page calls set
        ``label_id``); they are not part of the cache key."""
        ...

    async def embed(self, texts: Sequence[str], *, paper_id: UUID | None = None) -> EmbeddingResult:
        """Embeds ``texts`` with the ``embed`` task's model (batched inside)."""
        ...


class ChatTool(BaseModel):
    """A tool offered to the model in a chat step (OpenAI/Mistral function-calling shape).
    ``parameters`` is a **flat** JSON Schema (no ``$ref``/``$defs``: Mistral rejects them)."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    parameters: dict[str, Any]


class ChatToolCall(BaseModel):
    """One tool call the model asked for, its arguments complete (all deltas assembled)."""

    model_config = ConfigDict(frozen=True)

    call_id: str
    name: str
    arguments_json: str


class ChatTurnMessage(BaseModel):
    """One message of a chat step's context. ``assistant`` messages may carry ``tool_calls``;
    each ``tool`` message answers one call (``tool_call_id``) with the tool's JSON result."""

    model_config = ConfigDict(frozen=True)

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ChatToolCall, ...] = ()
    tool_call_id: str | None = None
    name: str | None = None
    """The tool's name, on ``tool`` messages."""


@dataclass(frozen=True)
class TextDelta:
    """A piece of the assistant's answer text, in order."""

    text: str


@dataclass(frozen=True)
class ToolCallRequest:
    """A tool call, emitted once its argument deltas are complete (calls are emitted in the
    order the model made them; several may arrive in one step)."""

    call: ChatToolCall


@dataclass(frozen=True)
class StreamEnd:
    """The last event of a step. ``usage.cost_usd`` is the step's cost; ``usage_estimated``
    is ``True`` when the provider sent no usage and the tokens were counted locally."""

    finish_reason: str
    """``stop``, ``tool_calls``, ``length``, or the provider's value."""
    usage: LlmUsage
    usage_estimated: bool = False


ChatStreamEvent = TextDelta | ToolCallRequest | StreamEnd
"""One event of :meth:`ChatLlmClient.stream_chat`."""


class ChatLlmClient(LlmClient, Protocol):
    """An ``LlmClient`` that can also stream a chat step with tool calls (the chat harness)."""

    def stream_chat(
        self,
        *,
        task: LlmTask,
        messages: Sequence[ChatTurnMessage],
        tools: Sequence[ChatTool],
        tool_choice: Literal["auto", "none"] = "auto",
        paper_id: UUID | None = None,
        on_usage: Callable[[LlmUsage, bool], None] | None = None,
    ) -> AsyncIterator[ChatStreamEvent]:
        """One streamed model step: ``TextDelta``/``ToolCallRequest`` events, then exactly one
        ``StreamEnd``. Never cached. Goes through the provider throttle and the secret scrubber;
        records one ``llm_usage`` row (``task``, ``paper_id``), also when the consumer stops
        early (the tokens already produced are counted). Raises ``LlmUnavailable`` (after
        retries) or ``LlmError`` **before the first event**; a failure after the first event
        raises ``LlmError`` with a scrubbed message and is never retried.

        ``on_usage`` (usage, estimated) is called exactly once per recorded ``llm_usage`` row,
        with the usage the client records - also when the consumer closes the stream early or
        the call fails after a response - so a caller can account a step's tokens and cost even
        without the ``StreamEnd``. It is never allowed to raise into the client, and it fires
        before the iteration ends, before an exception reaches the consumer, or before
        ``aclose()`` returns. For a retried call, each attempt records at most one row and the
        callback fires once per recorded attempt, so the summed callback usage equals the total
        cost of the ``llm_usage`` rows.
        """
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
