"""The LiteLLM-backed :class:`~paperz.contracts.llm.LlmClient` (design §12).

One structured chat call (``complete_structured``) does:

1. resolve the model from the runtime ``settings`` table (``llm.models[task]``, default
   ``mistral/mistral-large-4``) and compute the cache key
   ``sha256(task, model, prompt_version, messages, output_schema)``;
2. on a cache hit: validate the stored output, record a ``cached=True``, zero-cost usage row and
   return — no HTTP call. Concurrent identical calls are **single-flight**: one in-flight
   future per key, so N waiters cost one provider call;
3. otherwise call ``litellm.acompletion`` with the Pydantic model's JSON schema as
   ``response_format`` (``{"type": "json_schema", "json_schema": {name, schema, strict}}`` —
   passed through unchanged for ``mistral/...`` models in litellm 1.111 and natively supported by
   Mistral), inside the per-provider semaphore and the RPS bucket;
4. validate the answer with the Pydantic model; on failure send the validation error back once
   (repair retry) and validate again — two failures raise :class:`LlmError`;
5. record usage (tokens, cost from LiteLLM's bundled price map or ``llm.prices``) and store the
   output in the cache.

Errors: 429/5xx/timeouts are retried with exponential backoff + full jitter (reusing
:mod:`paperz.core.http`'s policy), honouring ``Retry-After`` when the provider sends it (litellm
exposes the original response headers as ``exc.litellm_response_headers``); after the retry budget
they raise :class:`LlmUnavailable` so the queue defers without consuming an attempt. 400 /
context-too-long / auth errors raise :class:`LlmError` immediately. LiteLLM's own retries are off
(``num_retries=0`` per call, ``litellm.num_retries = 0``, and ``DEFAULT_MAX_RETRIES=0`` for the
OpenAI-SDK clients litellm builds on the mistral embedding path — see :mod:`paperz.llm`), so
there is exactly one retry policy: one HTTP request per client attempt. Every message that leaves
this module — exception messages, their whole cause/context chain, and log records — is scrubbed
of the API key (the scrubber tracks the *current* settings key, so a rotated key is covered too).

The API key comes from ``get_settings().mistral_api_key`` and is passed per call as ``api_key``; it
is never part of a URL, a cache key, a fixture or a log line. ``llm_api_base`` (dev/E2E mock) is
passed as ``api_base`` when set: litellm normalises it with ``ensure_api_route(base, "v1")`` and
POSTs to ``{api_base}/chat/completions`` / ``{api_base}/embeddings`` — the OpenAI-compatible shape
the mock speaks.
"""

import asyncio
import json
import logging
import random
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, TypeVar, cast
from uuid import UUID

import anyio
import litellm
from litellm.exceptions import (
    APIConnectionError,
    APIError,
    BadGatewayError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import (
    EMBEDDING_DIM,
    ChatStreamEvent,
    ChatTool,
    ChatToolCall,
    ChatTurnMessage,
    EmbeddingResult,
    LlmCacheRepo,
    LlmError,
    LlmMessage,
    LlmResult,
    LlmUnavailable,
    LlmUsage,
    PromptRepo,
    StreamEnd,
    TextDelta,
    ToolCallRequest,
    UsageRecorder,
)
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.http import MAX_ATTEMPTS, backoff_delay, parse_retry_after, utcnow
from paperz.core.settings import Settings, get_settings
from paperz.llm.cache import ContextualLlmCacheRepo, chat_cache_key, embed_cache_key
from paperz.llm.cost import cost_usd
from paperz.llm.pg_repos import PgLlmCacheRepo, PgPromptRepo, PgUsageRecorder
from paperz.llm.redaction import SecretScrubber, install_log_redaction, scrub_exception
from paperz.llm.settings import (
    DEFAULT_EMBED_BATCH_SIZE,
    DbSettingsReader,
    LlmRuntimeSettings,
    ModelPrice,
    SettingsReader,
)
from paperz.llm.throttle import LlmThrottle, provider_of

__all__ = ["LiteLlmClient", "build_llm_client", "create_llm_client", "response_format_for"]

logger = logging.getLogger(__name__)

OutputT = TypeVar("OutputT", bound=BaseModel)

Clock = Callable[[], datetime]
Sleep = Callable[[float], Awaitable[None]]
Rng = Callable[[float, float], float]

#: HTTP timeout for one chat call / one embedding batch. Chat calls on reasoning models can
#: legitimately take minutes (a 20-edge citation batch), so this is generous.
CHAT_TIMEOUT_S = 300.0
#: ``reasoning_effort`` sent to models LiteLLM marks as reasoning models (mistral-large-4 is one).
#: The provider default spends most output tokens on hidden reasoning (live: ~8.5k output
#: tokens per 20-edge citation batch, timing out at 120 s); paperz's tasks are extraction and
#: classification over provided text, where "low" gives the same answers for a fraction of the
#: tokens. ``None`` leaves the provider default.
DEFAULT_REASONING_EFFORT: str | None = "low"
EMBED_TIMEOUT_S = 60.0
#: Floor for the defer delay once the retry budget is exhausted, so a flapping provider cannot
#: make the dispatcher spin (the runner clamps to >= 1 s anyway).
MIN_UNAVAILABLE_RETRY_AFTER_S = 30.0
#: prompt_version stored on llm_cache rows for embedding entries (embeddings have no prompt).
EMBED_PROMPT_VERSION = ""

#: LiteLLM exceptions that mean "try again later" (429 / 5xx / connection / timeout).
_TRANSIENT_TYPES: tuple[type[BaseException], ...] = (
    RateLimitError,
    ServiceUnavailableError,
    InternalServerError,
    BadGatewayError,
    Timeout,
    APIConnectionError,
)


def response_format_for(output_model: type[BaseModel]) -> dict[str, Any]:
    """The ``response_format`` sent to the provider: the Pydantic model's JSON schema in Mistral's
    native structured-output shape."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": output_model.__name__,
            "schema": output_model.model_json_schema(),
            "strict": True,
        },
    }


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, _TRANSIENT_TYPES):
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(exc, APIError) and (
        status == 429 or (isinstance(status, int) and status >= 500)
    )


def _retry_after_s(exc: BaseException, now: datetime) -> float | None:
    """The ``Retry-After`` header of the failed response, in seconds from ``now``, if any.

    LiteLLM attaches the original response headers as ``exc.litellm_response_headers`` (the
    ``exc.response`` it rebuilds drops them), so that is checked first, then ``exc.response`` and
    ``exc.headers``.
    """
    headers: Any = getattr(exc, "litellm_response_headers", None)
    if not isinstance(headers, Mapping):
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
    if not isinstance(headers, Mapping):
        headers = getattr(exc, "headers", None)
    if isinstance(headers, Mapping):
        value = headers.get("retry-after")
        if value is not None:
            return parse_retry_after(str(value), now)
    return None


def _content_of(response: Any) -> str:
    """The assistant message content of a chat response (a string for Mistral)."""
    choices = getattr(response, "choices", None) or []
    if not choices:
        raise LlmError("llm response has no choices")
    content = getattr(getattr(choices[0], "message", None), "content", None)
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):  # some providers return content parts
        return "".join(
            part.get("text", "") if isinstance(part, dict) else str(getattr(part, "text", ""))
            for part in content
        )
    return str(content)


def _vector_of(entry: Any) -> list[float]:
    """The embedding vector of one ``response.data`` entry (a dict in litellm 1.111)."""
    raw = entry.get("embedding") if isinstance(entry, dict) else getattr(entry, "embedding", None)
    if not isinstance(raw, list):
        raise LlmError("embedding response entry has no vector")
    return [float(x) for x in raw]


def _entry_index(entry: Any, batch_size: int) -> int | None:
    """The ``index`` field of one ``response.data`` entry when it is a valid position in the
    request batch, else ``None``."""
    index = entry.get("index") if isinstance(entry, dict) else getattr(entry, "index", None)
    if isinstance(index, int) and 0 <= index < batch_size and isinstance(index, bool) is False:
        return index
    return None


def _map_embedding_data(data: Any, batch: list[int]) -> list[tuple[int, list[float]]]:
    """Map ``response.data`` entries to ``(text_index, vector)`` pairs.

    Providers label each vector with its position in the request via ``index`` and litellm passes
    ``data`` through in provider order, which may differ from the request order — so entries are
    mapped **by their ``index``** (validated against the batch size, duplicates rejected) and only
    fall back to positional mapping when the field is absent. Mapping positionally would silently
    swap vectors between texts and cache each vector under the wrong text's key.
    """
    entries = list(data)
    if len(entries) != len(batch):
        raise LlmError(
            f"embedding response returned {len(entries)} vectors for {len(batch)} inputs"
        )
    indices = [_entry_index(entry, len(batch)) for entry in entries]
    if all(index is not None for index in indices):
        assert all(i is not None for i in indices)
        if len(set(indices)) != len(indices):
            raise LlmError("embedding response has duplicate index values")
        return [
            (batch[cast(int, index)], _vector_of(entry))
            for index, entry in zip(indices, entries, strict=True)
        ]
    return [
        (text_index, _vector_of(entry)) for text_index, entry in zip(batch, entries, strict=True)
    ]


def _cached_vector(cached: dict[str, object] | None) -> list[float] | None:
    if cached is None:
        return None
    vector = cached.get("vector")
    if isinstance(vector, list) and all(isinstance(x, (int, float)) for x in vector):
        return [float(x) for x in vector]
    return None


def _token_count(usage_obj: Any, field: str) -> int:
    if usage_obj is None:
        return 0
    value = getattr(usage_obj, field, 0)
    return int(value) if value is not None else 0


_REPAIR_INSTRUCTION = (
    "Your previous response did not validate against the required JSON schema. "
    "Validation error:\n{error}\n"
    "Respond again with a single JSON object that conforms to the schema."
)


def _retrieve_future_exception(future: "asyncio.Future[Any]") -> None:
    """Mark a single-flight future's exception as retrieved so asyncio does not warn when the
    creating call fails with no waiters; waiters still receive it via ``await``."""
    if not future.cancelled():
        future.exception()


# --- streaming chat (sprint 7) ---------------------------------------------------------------


def _chat_messages_for_litellm(messages: Sequence[ChatTurnMessage]) -> list[dict[str, Any]]:
    """The provider message list for one chat step: ``ChatTurnMessage`` -> the OpenAI shape
    (assistant ``tool_calls`` as function calls, ``tool`` messages with ``tool_call_id``)."""
    out: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            out.append(
                {
                    "role": "assistant",
                    "content": message.content,
                    "tool_calls": [
                        {
                            "id": call.call_id,
                            "type": "function",
                            "function": {"name": call.name, "arguments": call.arguments_json},
                        }
                        for call in message.tool_calls
                    ],
                }
            )
        elif message.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id or "",
                    "name": message.name or "",
                    "content": message.content,
                }
            )
        else:
            out.append({"role": message.role, "content": message.content})
    return out


def _chat_tools_for_litellm(tools: Sequence[ChatTool]) -> list[dict[str, Any]]:
    """The provider tool list: ``ChatTool`` -> the OpenAI function-calling shape."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


@dataclass
class _CallAssembly:
    """One tool call being assembled from its delta fragments, keyed by ``index``."""

    index: int
    call_id: str = ""
    name: str = ""
    arguments: list[str] = field(default_factory=list)

    def build(self) -> ChatToolCall:
        arguments = "".join(self.arguments).strip()
        return ChatToolCall(
            call_id=self.call_id or f"call_{self.index}",
            name=self.name,
            arguments_json=arguments if arguments else "{}",
        )


def _emit_ready_calls(calls: dict[int, _CallAssembly], emitted: set[int]) -> list[ToolCallRequest]:
    """The ``ToolCallRequest`` events of every assembled call not emitted yet, in index order.
    Calls are emitted only when the stream has ended: until then a provider may still send
    fragments for an earlier index, so no index is declared complete mid-stream."""
    indexes = sorted(i for i in calls if i not in emitted)
    events = [ToolCallRequest(call=calls[i].build()) for i in indexes]
    emitted.update(indexes)
    return events


def _absorb_tool_call_fragment(calls: dict[int, _CallAssembly], fragment: Any) -> None:
    """Absorb one ``delta.tool_calls`` entry into ``calls``: ``id`` and ``name`` from the first
    fragment, argument strings concatenated.

    The fragment's ``index`` keys the call, but a fragment without an index — or one whose
    ``id`` differs from the call already at that index — starts a **new** slot instead of being
    merged into it (two complete calls must never concatenate into one)."""
    index = getattr(fragment, "index", None)
    if not isinstance(index, int) or isinstance(index, bool):
        index = None
    call_id = getattr(fragment, "id", None)
    call_id = call_id if isinstance(call_id, str) and call_id else None
    if (
        index is not None
        and index in calls
        and call_id is not None
        and calls[index].call_id
        and calls[index].call_id != call_id
    ):
        index = None  # a new call id at a used index: a new call starts
    if index is None:
        # reuse the slot of the same call id when there is one, else take a fresh index
        index = next(
            (i for i, a in calls.items() if call_id is not None and a.call_id == call_id), None
        )
        if index is None:
            index = max(calls) + 1 if calls else 0
    assembly = calls.get(index)
    if assembly is None:
        assembly = _CallAssembly(index=index)
        calls[index] = assembly
    if call_id is not None:
        assembly.call_id = call_id
    function = getattr(fragment, "function", None)
    if function is not None:
        name = getattr(function, "name", None)
        if isinstance(name, str) and name:
            assembly.name = name
        arguments = getattr(function, "arguments", None)
        if isinstance(arguments, str):
            assembly.arguments.append(arguments)
        elif arguments:
            assembly.arguments.append(json.dumps(arguments))


def _count_tokens_locally(
    model: str,
    request_messages: Sequence[Mapping[str, Any]],
    produced_text: str,
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    tool_choice: str | None = None,
) -> tuple[int, int]:
    """``(input_tokens, output_tokens)`` counted with LiteLLM's token counter (the fallback when
    the provider sends no usage chunk), with a chars/4 floor if the counter itself fails.

    The tool schemas count towards the input tokens (``tools=``/``tool_choice=``), and
    ``produced_text`` includes the reasoning text the provider billed but we never yield."""
    tool_kwargs: dict[str, Any] = {}
    if tools:
        tool_kwargs["tools"] = list(tools)
        if tool_choice is not None:
            tool_kwargs["tool_choice"] = tool_choice
    try:
        input_tokens = litellm.token_counter(
            model=model, messages=list(request_messages), **tool_kwargs
        )
    except Exception:
        input_tokens = max(1, sum(len(str(m.get("content", ""))) for m in request_messages) // 4)
    try:
        output_tokens = litellm.token_counter(model=model, text=produced_text)
    except Exception:
        output_tokens = max(1, len(produced_text) // 4)
    return int(input_tokens), int(output_tokens)


def _stream_usage(
    *,
    model: str,
    request_messages: Sequence[Mapping[str, Any]],
    produced_text: str,
    request_tools: Sequence[dict[str, Any]],
    tool_choice: str,
    provider_usage: tuple[int, int] | None,
    prices: Mapping[str, ModelPrice],
) -> tuple[LlmUsage, bool]:
    """The usage of one streamed step and whether it was estimated (counted locally because the
    provider sent no usage chunk)."""
    if provider_usage is not None:
        input_tokens, output_tokens = provider_usage
        estimated = False
    else:
        input_tokens, output_tokens = _count_tokens_locally(
            model,
            request_messages,
            produced_text,
            tools=request_tools,
            tool_choice=tool_choice,
        )
        estimated = True
    return (
        LlmUsage(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost_usd(
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                prices=prices,
            ),
            cached=False,
        ),
        estimated,
    )


async def _aclose_stream(stream: Any) -> None:
    """Close the provider stream (``CustomStreamWrapper.aclose``) so an early-closed consumer
    does not leave the HTTP response open with the provider still generating."""
    aclose = getattr(stream, "aclose", None)
    if aclose is None:
        return
    try:
        await aclose()
    except Exception:
        logger.debug("closing the provider stream failed", exc_info=True)


def _reported_usage_of_stream(stream: Any) -> tuple[int, int] | None:
    """The ``(prompt, completion)`` tokens the **provider** reported in its usage chunks, or
    ``None`` when it sent none. When several chunks carry usage (cumulative usage), the **last**
    one wins.

    LiteLLM strips ``usage`` from the chunks it yields to the consumer and records the raw chunks
    on the stream wrapper (``stream.chunks``), then appends a final chunk whose usage is the
    assembled one — the provider's when it sent one, else computed locally by LiteLLM. So the
    provider-reported usage is read from the recorded chunks, not from the yielded ones."""
    reported: tuple[int, int] | None = None
    for recorded in getattr(stream, "chunks", None) or []:
        usage = getattr(recorded, "usage", None)
        if usage is not None and getattr(usage, "prompt_tokens", None) is not None:
            reported = (
                _token_count(usage, "prompt_tokens"),
                _token_count(usage, "completion_tokens"),
            )
    return reported


def _scrub_stream_exception(exc: BaseException, scrubber: SecretScrubber) -> None:
    """Scrub a streaming failure's whole chain, including LiteLLM's ``original_exception``
    attribute: ``MidStreamFallbackError`` keeps the wrapped provider exception there, outside
    the ``__cause__``/``__context__`` chain :func:`scrub_exception` walks, and renders it in
    ``str()``."""
    scrub_exception(exc, scrubber)
    seen = {id(exc)}
    stack = [exc]
    while stack:
        current = stack.pop()
        original = getattr(current, "original_exception", None)
        if isinstance(original, BaseException) and id(original) not in seen:
            seen.add(id(original))
            scrub_exception(original, scrubber)
            stack.append(original)


class LiteLlmClient:
    """The production :class:`~paperz.contracts.llm.LlmClient` over LiteLLM + Mistral.

    Collaborators are injected (cache, usage recorder, settings reader, throttle, clock/sleep/rng)
    so tests run it against respx with the contract fakes and a fake clock — no live network, no
    real key, no real waiting. ``engine``/``prompts`` are only attached by the factories
    (:func:`build_llm_client` / :func:`create_llm_client`) for one-off callers such as the eval
    harness; the client itself needs only cache/usage/reader.
    """

    def __init__(
        self,
        settings: Settings,
        reader: SettingsReader | None = None,
        *,
        cache: LlmCacheRepo,
        usage: UsageRecorder,
        throttle: LlmThrottle | None = None,
        embed_batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
        chat_timeout_s: float = CHAT_TIMEOUT_S,
        embed_timeout_s: float = EMBED_TIMEOUT_S,
        max_attempts: int = MAX_ATTEMPTS,
        clock: Clock = utcnow,
        sleep: Sleep = asyncio.sleep,
        rng: Rng = random.uniform,
        engine: AsyncEngine | None = None,
        prompts: PromptRepo | None = None,
        reasoning_effort: str | None = DEFAULT_REASONING_EFFORT,
    ) -> None:
        self._settings = settings
        self._reasoning_effort = reasoning_effort
        self._reader = reader
        self._cache = cache
        self._usage = usage
        self._throttle = throttle if throttle is not None else LlmThrottle()
        if embed_batch_size < 1:
            raise ValueError("embed_batch_size must be >= 1")
        self._embed_batch_size = embed_batch_size
        self._chat_timeout_s = chat_timeout_s
        self._embed_timeout_s = embed_timeout_s
        self._max_attempts = max_attempts
        self._clock = clock
        self._sleep = sleep
        self._rng = rng
        self.engine = engine
        self.prompts = prompts
        self._inflight: dict[str, asyncio.Future[LlmResult[Any]]] = {}
        self._scrubber = SecretScrubber()
        self._scrubber_secret: str | None = None

    async def aclose(self) -> None:
        """Dispose the engine attached by :func:`create_llm_client` (one-off callers)."""
        if self.engine is not None:
            await self.engine.dispose()

    def _scrubber_for_call(self) -> SecretScrubber:
        """A scrubber for the *current* settings key — ``Settings`` is mutable and process-wide
        (``get_settings()`` is cached), so a rotated key must be scrubbed too, not just the
        construction-time one."""
        key = self._settings.mistral_api_key
        secret = key.get_secret_value() if key is not None else None
        if secret != self._scrubber_secret:
            self._scrubber_secret = secret
            self._scrubber = SecretScrubber([secret])
        return self._scrubber

    def _scrub(self, text: str) -> str:
        return self._scrubber_for_call().scrub(text)

    async def _runtime(self) -> LlmRuntimeSettings:
        if self._reader is None:
            return LlmRuntimeSettings()
        return await self._reader.load()

    def _credentials(self) -> tuple[str | None, str | None]:
        """``(api_key, api_base)`` for one call. The key is passed per call and never stored
        anywhere else; ``api_base`` is the dev/E2E override (``PAPERZ_LLM_API_BASE``)."""
        key = self._settings.mistral_api_key
        api_key = key.get_secret_value() if key is not None else None
        api_base = self._settings.llm_api_base
        if api_key is None and api_base is None:
            raise LlmError(
                "no LLM credentials configured: set PAPERZ_MISTRAL_API_KEY "
                "(or PAPERZ_LLM_API_BASE to point at a mock)"
            )
        return api_key, api_base

    async def _cache_set(
        self,
        *,
        key: str,
        task: LlmTask,
        model: str,
        prompt_version: str,
        output: dict[str, object],
        usage: LlmUsage,
    ) -> None:
        """Store a cache entry. Postgres repos (``llm_cache`` has NOT NULL task/model/
        prompt_version columns) get them via ``set_with_context``; the frozen-contract fakes get
        plain ``set``."""
        cache = self._cache
        if isinstance(cache, ContextualLlmCacheRepo):
            await cache.set_with_context(
                key=key,
                task=task,
                model=model,
                prompt_version=prompt_version,
                output=output,
                usage=usage,
            )
        else:
            await cache.set(key, output, usage)

    async def _request_with_retries(
        self,
        *,
        model: str,
        max_parallel: int,
        requests_per_s: float,
        call: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Run one provider call under the throttle, retrying transient failures (429/5xx/timeout)
        with exponential backoff + full jitter, honouring ``Retry-After``. Permanent failures
        raise :class:`LlmError`; a drained budget raises :class:`LlmUnavailable`.

        The caught provider exception is scrubbed **in place** (args, ``message``, whole
        cause/context chain) before it can be chained into a raised error, so a provider that
        echoes the API key in an error body cannot leak it through a traceback."""
        provider = provider_of(model)
        scrubber = self._scrubber_for_call()
        last_retry_after: float | None = None
        last_error = ""
        for attempt in range(1, self._max_attempts + 1):
            try:
                async with self._throttle.slot(
                    provider, max_parallel=max_parallel, requests_per_s=requests_per_s
                ):
                    return await call()
            except Exception as exc:
                scrub_exception(exc, scrubber)
                if not _is_transient(exc):
                    raise LlmError(
                        self._scrub(f"llm call to {provider} failed: {type(exc).__name__}: {exc}")
                    ) from exc
                last_error = self._scrub(f"{type(exc).__name__}: {exc}")
                retry_after = _retry_after_s(exc, self._clock())
                if retry_after is not None:
                    last_retry_after = max(last_retry_after or 0.0, retry_after)
                if attempt == self._max_attempts:
                    break
                delay = backoff_delay(attempt, self._rng)
                if last_retry_after is not None and last_retry_after > delay:
                    delay = last_retry_after
                logger.info(
                    "llm %s attempt %d/%d failed (%s), retrying in %.1fs",
                    provider,
                    attempt,
                    self._max_attempts,
                    last_error,
                    delay,
                )
                await self._sleep(delay)
        retry_after_s = max(MIN_UNAVAILABLE_RETRY_AFTER_S, last_retry_after or 0.0)
        raise LlmUnavailable(
            retry_after_s,
            self._scrub(
                f"llm provider {provider} unavailable after {self._max_attempts} attempts "
                f"({last_error})"
            ),
        )

    def _reasoning_kwargs(self, model: str) -> dict[str, str]:
        """``{"reasoning_effort": ...}`` for reasoning models (per LiteLLM's model table), else
        nothing: non-reasoning models would reject or ignore the parameter."""
        if self._reasoning_effort is None:
            return {}
        try:
            supported = bool(litellm.supports_reasoning(model=model))
        except Exception:  # unknown model / LiteLLM internals changing: send nothing
            supported = False
        return {"reasoning_effort": self._reasoning_effort} if supported else {}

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
        runtime = await self._runtime()
        model = runtime.model_for(task)
        key = chat_cache_key(
            task=task,
            model=model,
            prompt_version=prompt_version,
            messages=messages,
            output_model=output_model,
        )
        cached = await self._cache.get(key)
        if cached is not None:
            try:
                cached_output = output_model.model_validate(cached)
            except ValidationError:
                # Cannot happen (the key covers the output schema), but never serve a bad entry.
                logger.warning("llm cache entry %s… does not validate; refetching", key[:12])
            else:
                cached_usage = LlmUsage(
                    model=model,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=0.0,
                    cached=True,
                )
                await self._usage.record(
                    task=task, usage=cached_usage, paper_id=paper_id, label_id=label_id
                )
                return LlmResult(output=cached_output, usage=cached_usage)

        # Single-flight: concurrent calls with the same key share one provider call.
        inflight = self._inflight.get(key)
        if inflight is not None:
            return cast("LlmResult[OutputT]", await inflight)
        future: asyncio.Future[LlmResult[Any]] = asyncio.get_running_loop().create_future()
        future.add_done_callback(_retrieve_future_exception)
        self._inflight[key] = future
        try:
            result = await self._complete_uncached(
                task=task,
                model=model,
                key=key,
                messages=messages,
                output_model=output_model,
                prompt_version=prompt_version,
                paper_id=paper_id,
                label_id=label_id,
                runtime=runtime,
            )
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        else:
            if not future.done():
                future.set_result(result)
            return result
        finally:
            self._inflight.pop(key, None)

    async def _complete_uncached[OutputT: BaseModel](
        self,
        *,
        task: LlmTask,
        model: str,
        key: str,
        messages: Sequence[LlmMessage],
        output_model: type[OutputT],
        prompt_version: str,
        paper_id: UUID | None,
        label_id: UUID | None,
        runtime: LlmRuntimeSettings,
    ) -> LlmResult[OutputT]:
        """The cache-miss path of :meth:`complete_structured`: one provider call (plus at most one
        repair retry), then usage recording and caching."""
        api_key, api_base = self._credentials()
        response_format = response_format_for(output_model)
        current: list[LlmMessage] = [
            LlmMessage(role=message["role"], content=message["content"]) for message in messages
        ]
        input_tokens = 0
        output_tokens = 0
        got_response = False
        output: OutputT | None = None
        usage: LlmUsage | None = None
        reasoning = self._reasoning_kwargs(model)
        try:
            for repair in (0, 1):

                async def call(messages_now: list[LlmMessage] = current) -> Any:
                    return await litellm.acompletion(
                        model=model,
                        messages=messages_now,
                        api_key=api_key,
                        api_base=api_base,
                        response_format=response_format,
                        num_retries=0,  # one retry policy: ours
                        timeout=self._chat_timeout_s,
                        **reasoning,
                    )

                response = await self._request_with_retries(
                    model=model,
                    max_parallel=runtime.max_parallel,
                    requests_per_s=runtime.requests_per_s,
                    call=call,
                )
                got_response = True
                usage_obj = getattr(response, "usage", None)
                input_tokens += _token_count(usage_obj, "prompt_tokens")
                output_tokens += _token_count(usage_obj, "completion_tokens")
                raw = _content_of(response)
                try:
                    output = output_model.model_validate(json.loads(raw))
                    break
                except (ValidationError, ValueError, TypeError) as exc:
                    if repair:
                        raise LlmError(
                            self._scrub(
                                f"llm output for task {task.value} failed validation twice: {exc}"
                            )
                        ) from exc
                    logger.info(
                        "llm output for task %s invalid, sending one repair retry", task.value
                    )
                    current = [
                        *current,
                        {"role": "assistant", "content": raw},
                        {"role": "user", "content": _REPAIR_INSTRUCTION.format(error=exc)},
                    ]
        finally:
            # Record whatever the provider actually answered (a validation failure still spent
            # tokens; a zero-token 2xx still counts as a call). Calls that never got a 2xx
            # (LlmUnavailable / permanent 4xx) record nothing.
            if got_response:
                usage = LlmUsage(
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_usd=cost_usd(
                        model=model,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        prices=runtime.prices,
                    ),
                )
                await self._usage.record(
                    task=task, usage=usage, paper_id=paper_id, label_id=label_id
                )
        assert output is not None and usage is not None
        await self._cache_set(
            key=key,
            task=task,
            model=model,
            prompt_version=prompt_version,
            output=output.model_dump(mode="json"),
            usage=usage,
        )
        return LlmResult(output=output, usage=usage)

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
        """One streamed chat step with tool calls (``ChatLlmClient``): text deltas, complete
        tool-call requests and exactly one final ``StreamEnd``, over
        ``litellm.acompletion(stream=True, tools=...)`` with
        ``stream_options={"include_usage": True}``.

        The provider throttle slot is held for the whole stream. Retries (the same transient
        detection and backoff as :meth:`complete_structured`) happen only before the first event
        is yielded; a failure after that raises :class:`LlmError` with a scrubbed message and is
        never retried. One ``llm_usage`` row (``task``, ``paper_id``) is recorded in a ``finally``
        — also when the consumer stops early — with the usage from the provider's final chunk
        when present, else counted locally (``usage_estimated``). Never cached.

        ``on_usage`` is called exactly once per recorded ``llm_usage`` row (see
        :meth:`ChatLlmClient.stream_chat`): with the usage of a completed stream, with the partial
        usage of an early-closed or mid-stream-failed one, and once per recorded attempt of a
        retried call, so the summed callback usage equals the ``llm_usage`` rows' total cost.
        """
        return self._stream_chat_events(
            task=task,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            paper_id=paper_id,
            on_usage=on_usage,
        )

    async def _record_stream_usage(
        self,
        *,
        task: LlmTask,
        paper_id: UUID | None,
        usage: LlmUsage,
        estimated: bool,
        provider: str,
        on_usage: Callable[[LlmUsage, bool], None] | None = None,
    ) -> None:
        """Record one streamed step's ``llm_usage`` row, shielded from cancellation (an
        anyio-level cancellation - e.g. sse-starlette closing the response - must not lose it),
        report it to ``on_usage`` exactly once for this row, and never let a recorder failure
        or a callback failure escape into the generator."""
        if estimated:
            logger.info(
                "llm stream to %s: the provider sent no usage chunk; tokens counted locally "
                "(usage_estimated)",
                provider,
            )
        if on_usage is not None:
            try:
                on_usage(usage, estimated)
            except Exception:
                logger.warning("llm stream on_usage callback failed", exc_info=True)
        try:
            with anyio.CancelScope(shield=True):
                await self._usage.record(task=task, usage=usage, paper_id=paper_id)
        except Exception:
            logger.warning("llm stream usage recording failed", exc_info=True)

    async def _stream_chat_events(
        self,
        *,
        task: LlmTask,
        messages: Sequence[ChatTurnMessage],
        tools: Sequence[ChatTool],
        tool_choice: Literal["auto", "none"],
        paper_id: UUID | None,
        on_usage: Callable[[LlmUsage, bool], None] | None = None,
    ) -> AsyncIterator[ChatStreamEvent]:
        runtime = await self._runtime()
        model = runtime.model_for(task)
        provider = provider_of(model)
        api_key, api_base = self._credentials()
        request_messages = _chat_messages_for_litellm(messages)
        request_tools = _chat_tools_for_litellm(tools)
        request: dict[str, Any] = {
            "model": model,
            "messages": request_messages,
            "tools": request_tools,
            "tool_choice": tool_choice,
            "stream": True,
            "stream_options": {"include_usage": True},
            "api_key": api_key,
            "api_base": api_base,
            "num_retries": 0,  # one retry policy: ours
            "timeout": self._chat_timeout_s,
            **self._reasoning_kwargs(model),
        }
        scrubber = self._scrubber_for_call()
        got_response = False
        try:
            last_error = ""
            last_retry_after: float | None = None
            completed = False
            for attempt in range(1, self._max_attempts + 1):
                # Per-attempt state: a retry after a partial stream must not reuse it, and the
                # finally below must judge only the last attempt (no phantom usage row).
                got_response = False
                text_parts: list[str] = []
                reasoning_parts: list[str] = []
                calls: dict[int, _CallAssembly] = {}
                emitted: set[int] = set()
                finish_reason: str | None = None
                provider_usage: tuple[int, int] | None = None
                attempt_got_response = False
                attempt_recorded = False
                yielded = False
                try:
                    # The throttle slot is held while the provider streams, and released
                    # before the trailing events are yielded.
                    async with self._throttle.slot(
                        provider,
                        max_parallel=runtime.max_parallel,
                        requests_per_s=runtime.requests_per_s,
                    ):
                        stream = await litellm.acompletion(**request)
                        attempt_got_response = True
                        got_response = True
                        try:
                            async for chunk in stream:
                                choices = getattr(chunk, "choices", None) or []
                                if choices:
                                    choice = choices[0]
                                    reason = getattr(choice, "finish_reason", None)
                                    if isinstance(reason, str) and reason:
                                        finish_reason = reason
                                    delta = getattr(choice, "delta", None)
                                    if delta is not None:
                                        content = getattr(delta, "content", None)
                                        if isinstance(content, str) and content:
                                            text_parts.append(content)
                                            yielded = True
                                            yield TextDelta(text=content)
                                        reasoning = getattr(delta, "reasoning_content", None)
                                        if isinstance(reasoning, str) and reasoning:
                                            # billed as output, never yielded nor stored
                                            reasoning_parts.append(reasoning)
                                        blocks = getattr(delta, "thinking_blocks", None) or []
                                        for block in blocks:
                                            block_text = getattr(block, "thinking", None)
                                            if block_text is None and isinstance(block, dict):
                                                block_text = block.get("thinking")
                                            if isinstance(block_text, str) and block_text:
                                                reasoning_parts.append(block_text)
                                        fragments = getattr(delta, "tool_calls", None) or []
                                        for fragment in fragments:
                                            _absorb_tool_call_fragment(calls, fragment)
                        finally:
                            # An early-closed consumer must not leave the provider stream open.
                            await _aclose_stream(stream)
                    # The slot is released here: the trailing events and the usage recording
                    # happen outside it, so a consumer stopping after StreamEnd without
                    # closing holds nothing.
                    provider_usage = _reported_usage_of_stream(stream)
                    produced = (
                        "".join(text_parts)
                        + "".join(reasoning_parts)
                        + "".join("".join(assembly.arguments) for assembly in calls.values())
                    )
                    usage, estimated = _stream_usage(
                        model=model,
                        request_messages=request_messages,
                        produced_text=produced,
                        request_tools=request_tools,
                        tool_choice=tool_choice,
                        provider_usage=provider_usage,
                        prices=runtime.prices,
                    )
                    await self._record_stream_usage(
                        task=task,
                        paper_id=paper_id,
                        usage=usage,
                        estimated=estimated,
                        provider=provider,
                        on_usage=on_usage,
                    )
                    attempt_recorded = True
                    completed = True
                    # Tool calls are emitted only once the stream has ended, in index order.
                    for event in _emit_ready_calls(calls, emitted):
                        yield event
                    yield StreamEnd(
                        finish_reason=finish_reason or "stop",
                        usage=usage,
                        usage_estimated=estimated,
                    )
                    break
                except Exception as exc:
                    _scrub_stream_exception(exc, scrubber)
                    if attempt_got_response and not attempt_recorded:
                        # The provider bills a partial stream: record what it produced (estimated).
                        partial = (
                            "".join(text_parts)
                            + "".join(reasoning_parts)
                            + "".join("".join(assembly.arguments) for assembly in calls.values())
                        )
                        partial_usage, _estimated = _stream_usage(
                            model=model,
                            request_messages=request_messages,
                            produced_text=partial,
                            request_tools=request_tools,
                            tool_choice=tool_choice,
                            provider_usage=None,
                            prices=runtime.prices,
                        )
                        await self._record_stream_usage(
                            task=task,
                            paper_id=paper_id,
                            usage=partial_usage,
                            estimated=True,
                            provider=provider,
                            on_usage=on_usage,
                        )
                        attempt_recorded = True
                    if yielded:
                        # Past the first event: never retried, scrubbed message only.
                        raise LlmError(
                            self._scrub(
                                f"llm stream to {provider} failed after the first event: "
                                f"{type(exc).__name__}: {exc}"
                            )
                        ) from exc
                    if not _is_transient(exc):
                        raise LlmError(
                            self._scrub(
                                f"llm call to {provider} failed: {type(exc).__name__}: {exc}"
                            )
                        ) from exc
                    last_error = self._scrub(f"{type(exc).__name__}: {exc}")
                    retry_after = _retry_after_s(exc, self._clock())
                    if retry_after is not None:
                        last_retry_after = max(last_retry_after or 0.0, retry_after)
                    if attempt == self._max_attempts:
                        break
                    delay = backoff_delay(attempt, self._rng)
                    if last_retry_after is not None and last_retry_after > delay:
                        delay = last_retry_after
                    logger.info(
                        "llm %s stream attempt %d/%d failed (%s), retrying in %.1fs",
                        provider,
                        attempt,
                        self._max_attempts,
                        last_error,
                        delay,
                    )
                    await self._sleep(delay)
            if not completed:
                retry_after_s = max(MIN_UNAVAILABLE_RETRY_AFTER_S, last_retry_after or 0.0)
                raise LlmUnavailable(
                    retry_after_s,
                    self._scrub(
                        f"llm provider {provider} unavailable after {self._max_attempts} "
                        f"attempts ({last_error})"
                    ),
                )
        finally:
            # Also record when the consumer stops early (generator close or cancellation) before
            # the stream ended; the last attempt's state is in scope.
            if got_response and not attempt_recorded:
                produced = (
                    "".join(text_parts)
                    + "".join(reasoning_parts)
                    + "".join("".join(assembly.arguments) for assembly in calls.values())
                )
                usage, estimated = _stream_usage(
                    model=model,
                    request_messages=request_messages,
                    produced_text=produced,
                    request_tools=request_tools,
                    tool_choice=tool_choice,
                    provider_usage=provider_usage,
                    prices=runtime.prices,
                )
                await self._record_stream_usage(
                    task=task,
                    paper_id=paper_id,
                    usage=usage,
                    estimated=estimated,
                    provider=provider,
                    on_usage=on_usage,
                )

    async def embed(self, texts: Sequence[str], *, paper_id: UUID | None = None) -> EmbeddingResult:
        runtime = await self._runtime()
        model = runtime.model_for(LlmTask.EMBED)
        api_key, api_base = self._credentials()
        keys = [embed_cache_key(model=model, text=text) for text in texts]
        vectors: list[list[float] | None] = [None] * len(texts)
        missing: list[int] = []
        for index, key in enumerate(keys):
            vector = _cached_vector(await self._cache.get(key))
            if vector is not None:
                vectors[index] = vector
            else:
                missing.append(index)

        input_tokens = 0
        got_response = False
        usage: LlmUsage | None = None
        try:
            if missing:
                for start in range(0, len(missing), self._embed_batch_size):
                    batch = missing[start : start + self._embed_batch_size]

                    async def call(batch_now: list[int] = batch) -> Any:
                        return await litellm.aembedding(
                            model=model,
                            input=[texts[i] for i in batch_now],
                            api_key=api_key,
                            api_base=api_base,
                            num_retries=0,
                            timeout=self._embed_timeout_s,
                        )

                    response = await self._request_with_retries(
                        model=model,
                        max_parallel=runtime.max_parallel,
                        requests_per_s=runtime.requests_per_s,
                        call=call,
                    )
                    got_response = True
                    input_tokens += _token_count(getattr(response, "usage", None), "prompt_tokens")
                    for text_index, vector in _map_embedding_data(response.data, batch):
                        if len(vector) != EMBEDDING_DIM:
                            raise LlmError(
                                f"model {model} returned {len(vector)}-dimensional vectors, "
                                f"expected {EMBEDDING_DIM} (EMBEDDING_DIM / the vector columns)"
                            )
                        vectors[text_index] = vector
                        await self._cache_set(
                            key=keys[text_index],
                            task=LlmTask.EMBED,
                            model=model,
                            prompt_version=EMBED_PROMPT_VERSION,
                            output={"vector": vector},
                            usage=LlmUsage(
                                model=model, input_tokens=0, output_tokens=0, cost_usd=None
                            ),
                        )
        finally:
            # Like the chat path: batches that got a 2xx are recorded even if a later batch
            # fails (its tokens were spent).
            if got_response:
                usage = LlmUsage(
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=0,
                    cost_usd=cost_usd(
                        model=model,
                        input_tokens=input_tokens,
                        output_tokens=0,
                        prices=runtime.prices,
                        call_type="embedding",
                    ),
                    cached=False,
                )
            else:
                usage = LlmUsage(
                    model=model, input_tokens=0, output_tokens=0, cost_usd=0.0, cached=True
                )
            await self._usage.record(task=LlmTask.EMBED, usage=usage, paper_id=paper_id)
        result: list[list[float]] = []
        for vector in vectors:
            assert vector is not None
            result.append(vector)
        return EmbeddingResult(vectors=result, usage=usage)


def build_llm_client(
    settings: Settings,
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    cache: LlmCacheRepo | None = None,
    usage: UsageRecorder | None = None,
    prompts: PromptRepo | None = None,
    **kwargs: Any,
) -> LiteLlmClient:
    """Production wiring over an existing session factory: :class:`DbSettingsReader` for the
    runtime settings and, by default, the Postgres repos (:class:`PgLlmCacheRepo`,
    :class:`PgUsageRecorder`, :class:`PgPromptRepo`). ``cache``/``usage``/``prompts`` stay
    injectable so tests can pass the contract fakes. A log filter scrubs the API key from the
    ``litellm``/``LiteLLM``/``paperz`` loggers and the root handlers."""
    key = settings.mistral_api_key
    install_log_redaction([key.get_secret_value() if key is not None else None])
    return LiteLlmClient(
        settings,
        DbSettingsReader(sessionmaker),
        cache=cache if cache is not None else PgLlmCacheRepo(sessionmaker),
        usage=usage if usage is not None else PgUsageRecorder(sessionmaker),
        prompts=prompts if prompts is not None else PgPromptRepo(sessionmaker),
        **kwargs,
    )


def create_llm_client(settings: Settings | None = None) -> LiteLlmClient:
    """A fully wired client for one-off callers (the eval harness,
    ``paperz.devtools.llm_eval.build_real_client``): engine + sessionmaker built from
    ``settings`` (or ``get_settings()``), Postgres repos, settings reader, log redaction. The
    returned client is a ``LlmClient``; its engine is attached as ``client.engine`` — dispose it
    via ``await client.aclose()`` when done."""
    settings = settings if settings is not None else get_settings()
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    client = build_llm_client(settings, sessionmaker, engine=engine)
    return client
