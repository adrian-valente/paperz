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
from datetime import datetime
from typing import Any, Literal, TypeVar, cast
from uuid import UUID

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
    ChatTurnMessage,
    EmbeddingResult,
    LlmCacheRepo,
    LlmError,
    LlmMessage,
    LlmResult,
    LlmUnavailable,
    LlmUsage,
    PromptRepo,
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
    ) -> AsyncIterator[ChatStreamEvent]:
        """One streamed chat step with tool calls (``ChatLlmClient``). Sprint 7, lane C1
        implements it over ``litellm.acompletion(stream=True, tools=...)``; until then it is not
        available."""
        raise NotImplementedError("stream_chat is implemented by sprint 7 lane C1")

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
