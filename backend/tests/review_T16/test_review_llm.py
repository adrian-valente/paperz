"""Adversarial review tests for T16 (paperz.llm) — structured output, repair retry,
error classification, key redaction, cache keys, cost accounting, throttling.

Each test states the review question it tries to break. Tests that FAIL against the
current implementation are the findings; tests that PASS are kept as regression tests.

No live network: respx mocks the Mistral-shaped endpoints (litellm's httpx transport
is used because ``paperz.llm`` sets ``disable_aiohttp_transport=True``); no real key.
"""

import asyncio
import json
import logging
import traceback
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr
from respx.router import MockRouter

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import InMemoryLlmCacheRepo, RecordingUsageRecorder
from paperz.contracts.llm import EMBEDDING_DIM, LlmError, LlmMessage, LlmUnavailable
from paperz.core.settings import Settings
from paperz.llm.client import LiteLlmClient
from paperz.llm.redaction import RedactSecretsLogFilter, install_log_redaction
from paperz.llm.settings import LlmRuntimeSettings
from paperz.llm.throttle import LlmThrottle
from tests.fixture_support import FakeClock, SleepRecorder

API_KEY = "sk-review-T16-not-a-real-key"
NEW_KEY = "sk-review-T16-rotated-key"
CHAT_URL = "https://api.mistral.ai/v1/chat/completions"
EMBED_URL = "https://api.mistral.ai/v1/embeddings"

MESSAGES: list[LlmMessage] = [
    {"role": "system", "content": "You classify papers."},
    {"role": "user", "content": "Classify: BERT"},
]


class TypeAnswer(BaseModel):
    primary_type: str
    confidence: float


GOOD = json.dumps({"primary_type": "method", "confidence": 0.9})


def chat_response(
    content: str, prompt_tokens: int = 11, completion_tokens: int = 7
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chat-1",
            "object": "chat.completion",
            "created": 1,
            "model": "mistral-large-4",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        },
    )


class StaticReader:
    def __init__(self, runtime: LlmRuntimeSettings | None = None) -> None:
        self.runtime = runtime if runtime is not None else LlmRuntimeSettings(requests_per_s=1000.0)

    async def load(self) -> LlmRuntimeSettings:
        return self.runtime


class Harness:
    def __init__(self, **client_kwargs: Any) -> None:
        self.clock = FakeClock()
        self.sleeps = SleepRecorder(self.clock)
        self.cache = InMemoryLlmCacheRepo()
        self.usage = RecordingUsageRecorder()
        self.throttle = LlmThrottle(clock=self.clock, sleep=self.sleeps, default_rate_per_s=1000.0)
        self.settings = Settings(env="test", mistral_api_key=SecretStr(API_KEY))
        self.client = LiteLlmClient(
            self.settings,
            StaticReader(),
            cache=self.cache,
            usage=self.usage,
            throttle=self.throttle,
            sleep=self.sleeps,
            rng=lambda lo, hi: (lo + hi) / 2,
            clock=self.clock,
            **client_kwargs,
        )

    async def complete(self, **kwargs: Any) -> Any:
        return await self.client.complete_structured(
            task=kwargs.pop("task", LlmTask.CLASSIFY_TYPE),
            messages=kwargs.pop("messages", MESSAGES),
            output_model=TypeAnswer,
            prompt_version=kwargs.pop("prompt_version", "classify_type@v1"),
            **kwargs,
        )

    async def embed(self, texts: list[str]) -> Any:
        return await self.client.embed(texts)


@pytest.fixture
def router() -> Any:
    with MockRouter(assert_all_mocked=True, assert_all_called=False) as mock_router:
        yield mock_router


@pytest.fixture(autouse=True)
def fresh_litellm_http_clients() -> Any:
    import litellm
    from litellm.caching.llm_caching_handler import LLMClientCache

    litellm.in_memory_llm_clients_cache = LLMClientCache()
    yield
    litellm.in_memory_llm_clients_cache = LLMClientCache()


# --- key leakage ---------------------------------------------------------------


async def test_raised_llm_error_cause_chain_does_not_leak_the_key(router: MockRouter) -> None:
    """Review question: when the provider echoes the key in an error body, does the key stay
    out of the *whole* exception (including the chained litellm cause), not just str(exc)?"""
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(401, json={"detail": f"invalid key {API_KEY}"})
    )
    harness = Harness()
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    assert API_KEY not in str(exc_info.value)  # the wrapped message is scrubbed ...
    full = "".join(traceback.format_exception(exc_info.value))
    assert API_KEY not in full, "the __cause__ chain still carries the raw provider error"


async def test_llm_unavailable_traceback_does_not_leak_the_key(router: MockRouter) -> None:
    """After the retry budget, LlmUnavailable's full traceback must not contain the key."""
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(429, json={"detail": f"key {API_KEY} rate limited"})
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable) as exc_info:
        await harness.complete()
    assert API_KEY not in str(exc_info.value)
    full = "".join(traceback.format_exception(exc_info.value))
    assert API_KEY not in full


def test_log_redaction_scrubs_child_logger_records() -> None:
    """The filter is installed on the ``paperz`` logger, but records logged to
    ``paperz.llm.client`` (a child) must still be scrubbed when they reach a handler."""
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    handler = Capture()
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    old_level = root.level
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    paperz_logger = logging.getLogger("paperz")
    saved_filters = list(paperz_logger.filters)
    try:
        install_log_redaction([API_KEY])
        logging.getLogger("paperz.llm.client").info("token was %s", API_KEY)
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        paperz_logger.filters = saved_filters
    assert records, "nothing captured"
    assert all(API_KEY not in r for r in records), f"child-logger record leaked: {records}"


def test_log_redaction_scrubs_exc_info_traceback_text() -> None:
    """``logger.exception(...)`` renders the traceback into the record; the filter must scrub
    that too, or the chained provider error (which can echo the key) reaches the logs."""
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(self.format(record))

    handler = Capture()
    handler.setFormatter(logging.Formatter("%(message)s"))
    root = logging.getLogger()
    old_level = root.level
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    paperz_logger = logging.getLogger("paperz")
    saved_filters = list(paperz_logger.filters)
    try:
        install_log_redaction([API_KEY])
        try:
            raise ValueError(f"provider said: key {API_KEY} invalid")
        except ValueError:
            logging.getLogger("paperz.llm.client").exception("llm call failed")
    finally:
        root.removeHandler(handler)
        root.setLevel(old_level)
        paperz_logger.filters = saved_filters
    assert records, "nothing captured"
    assert all(API_KEY not in r for r in records), f"traceback text leaked: {records}"


def test_log_redaction_covers_litellm_actual_logger_name() -> None:
    """litellm logs to the logger named ``LiteLLM`` (capital), not ``litellm``; the installed
    filter must be on the logger litellm actually uses."""
    litellm_logger = logging.getLogger("LiteLLM")
    saved = list(litellm_logger.filters)
    try:
        install_log_redaction([API_KEY])
        assert any(isinstance(f, RedactSecretsLogFilter) for f in litellm_logger.filters), (
            "no redaction filter on litellm's real logger 'LiteLLM'"
        )
    finally:
        litellm_logger.filters = saved


async def test_scrubber_tracks_the_current_settings_key(router: MockRouter) -> None:
    """The client reads the key from settings per call; if the key is rotated on the settings
    object, error scrubbing must track the *current* key, not the construction-time one."""
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(401, json={"detail": f"invalid key {NEW_KEY}"})
    )
    harness = Harness()
    harness.settings.mistral_api_key = SecretStr(NEW_KEY)
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    assert NEW_KEY not in str(exc_info.value)


async def test_key_never_appears_in_cache_keys_usage_or_results(router: MockRouter) -> None:
    """Passing regression: after a call, a cache hit and a repair, no cache key, usage record
    or result repr contains the key."""
    route = router.post(CHAT_URL).mock(
        side_effect=[chat_response(json.dumps({"primary_type": "method"})), chat_response(GOOD)]
    )
    harness = Harness()
    first = await harness.complete()
    second = await harness.complete()
    assert len(route.calls) == 2
    assert second.usage.cached is True
    blob = json.dumps(
        {
            "cache_keys": list(harness.cache.entries),
            "usage": [r.usage.__dict__ | {"task": r.task.value} for r in harness.usage.records],
            "result": first.result if hasattr(first, "result") else first.output.model_dump(),
        }
    )
    assert API_KEY not in blob


# --- error classification ------------------------------------------------------


async def test_read_timeout_is_transient_and_defers_not_fails(router: MockRouter) -> None:
    """A read timeout must be retried and end as LlmUnavailable (defer), never as a
    permanent LlmError that fails the queue item."""
    request = httpx.Request("POST", CHAT_URL)
    route = router.post(CHAT_URL).mock(side_effect=httpx.ReadTimeout("t/o", request=request))
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable) as exc_info:
        await harness.complete()
    assert exc_info.value.retry_after_s >= 30.0
    assert len(route.calls) == 2
    assert harness.usage.records == []


async def test_connect_error_is_transient_and_defers_not_fails(router: MockRouter) -> None:
    """Connection refused must end as LlmUnavailable (defer), not fail the item."""
    request = httpx.Request("POST", CHAT_URL)
    router.post(CHAT_URL).mock(side_effect=httpx.ConnectError("refused", request=request))
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.complete()


async def test_500_series_is_retried_then_defers(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        side_effect=lambda request: httpx.Response(502, json={"detail": "bad gateway"})
    )
    harness = Harness(max_attempts=3)
    with pytest.raises(LlmUnavailable):
        await harness.complete()
    assert len(route.calls) == 3


# --- structured output / repair -------------------------------------------------


async def test_zero_token_2xx_response_still_returns(router: MockRouter) -> None:
    """A 2xx with a zero usage object and a valid body must return the result, not crash."""
    router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD, 0, 0))
    harness = Harness()
    result = await harness.complete()
    assert result.output.confidence == 0.9
    assert result.usage.cached is False


async def test_non_json_2xx_twice_is_llm_error_not_crash(router: MockRouter) -> None:
    """A 200 with a non-JSON body is a validation failure: one repair, then LlmError."""
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response("<html>oops"))
    harness = Harness()
    with pytest.raises(LlmError):
        await harness.complete()
    assert len(route.calls) == 2


# --- embeddings -----------------------------------------------------------------


def _embed_payload(texts: list[str], reverse: bool) -> httpx.Response:
    data = [
        {"object": "embedding", "index": i, "embedding": [float(i + 1)] * EMBEDDING_DIM}
        for i in range(len(texts))
    ]
    if reverse:
        data.reverse()
    return httpx.Response(
        200,
        json={
            "object": "list",
            "model": "mistral-embed",
            "data": data,
            "usage": {"prompt_tokens": 4 * len(texts), "total_tokens": 4 * len(texts)},
        },
    )


async def test_out_of_order_embedding_data_is_mapped_by_index(router: MockRouter) -> None:
    """The provider labels each vector with ``index``; litellm passes ``data`` through in
    provider order. The client must map by that index, otherwise vectors are silently
    swapped — and cached under the wrong text's key."""

    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        return _embed_payload(texts, reverse=True)  # data[0].index == len-1

    route = router.post(EMBED_URL).mock(side_effect=handler)
    harness = Harness(embed_batch_size=8)
    texts = ["aa", "bb", "ccc"]
    result = await harness.embed(texts)
    assert len(route.calls) == 1
    # vector i must carry marker i+1 (its own index), not the position in the response
    assert [v[0] for v in result.vectors] == [1.0, 2.0, 3.0]
    # and the per-text cache must hold each text's own vector
    again = await harness.embed(["aa"])
    assert len(route.calls) == 1  # served from cache
    assert again.vectors[0][0] == 1.0


async def test_embed_partial_outage_still_records_spent_usage(router: MockRouter) -> None:
    """Batch 1 gets a 2xx (tokens spent), batch 2 503s until the budget ends -> LlmUnavailable.
    The spent tokens of batch 1 must still be usage-recorded (chat does this via finally)."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _embed_payload(json.loads(request.content)["input"], reverse=False)
        return httpx.Response(503, json={"detail": "overloaded"})

    router.post(EMBED_URL).mock(side_effect=handler)
    harness = Harness(embed_batch_size=2, max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.embed(["a", "bb", "ccc"])
    assert calls["n"] >= 3  # batch 1 answered once, batch 2 retried to the budget
    assert harness.usage.records, "tokens spent on the 2xx batch were never recorded"
    assert harness.usage.records[0].usage.input_tokens == 4 * 2


async def test_one_aembedding_call_makes_one_http_attempt(router: MockRouter) -> None:
    """'One retry policy' means litellm's own retries are off: a single embed attempt that
    gets a 503 must cost exactly one HTTP request (litellm.acompletion honours num_retries=0;
    litellm.aembedding in 1.111.0 does not — it always makes 3 attempts)."""
    route = router.post(EMBED_URL).mock(
        return_value=httpx.Response(503, json={"detail": "overloaded"})
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.embed(["a"])
    assert len(route.calls) == 2  # one request per client attempt


# --- concurrency / cache --------------------------------------------------------


async def test_concurrent_identical_calls_are_single_flight(router: MockRouter) -> None:
    """Two concurrent calls with the same cache key should cost one provider call, not two."""
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    harness = Harness()
    await asyncio.gather(harness.complete(), harness.complete())
    assert len(route.calls) == 1


async def test_cache_key_covers_taxonomy_version_and_schema(router: MockRouter) -> None:
    """Passing regression: prompt_version and the output schema are part of the key."""
    from paperz.llm.cache import chat_cache_key

    class OtherAnswer(BaseModel):
        note: str

    def key_for(prompt_version: str, output_model: type[BaseModel]) -> str:
        return chat_cache_key(
            task=LlmTask.CLASSIFY_TYPE,
            model="mistral/mistral-large-4",
            prompt_version=prompt_version,
            messages=MESSAGES,
            output_model=output_model,
        )

    v2 = key_for("classify_type@v1|paper_types@v2", TypeAnswer)
    assert v2 == key_for("classify_type@v1|paper_types@v2", TypeAnswer)
    assert v2 != key_for("classify_type@v1|paper_types@v3", TypeAnswer)
    assert v2 != key_for("classify_type@v1|paper_types@v2", OtherAnswer)
