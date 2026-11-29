"""Tests for :class:`paperz.llm.LiteLlmClient` (T16) against respx-mocked, Mistral-shaped HTTP
responses.

LiteLLM 1.111 routes ``mistral/...`` chat calls through its httpx handler to
``POST {api_base}/chat/completions`` (and embeddings to ``/embeddings``); ``paperz.llm`` sets
``litellm.disable_aiohttp_transport = True`` so the transport is plain httpx and respx intercepts
it (verified against the installed litellm source — with the default aiohttp transport respx
cannot see the requests). ``assert_all_mocked=True`` makes any unexpected request fail the test
instead of leaving the process, so no test can touch the live network. No real API key is used.
"""

import asyncio
import json
import math
import uuid
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, SecretStr
from respx.router import MockRouter

from paperz.contracts.domain import LlmTask
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.fakes import InMemoryLlmCacheRepo, RecordingUsageRecorder
from paperz.contracts.llm import (
    EMBEDDING_DIM,
    LlmClient,
    LlmError,
    LlmMessage,
    LlmUnavailable,
)
from paperz.core.settings import Settings
from paperz.llm.client import LiteLlmClient
from paperz.llm.settings import LlmRuntimeSettings, ModelPrice
from paperz.llm.throttle import LlmThrottle
from tests.fixture_support import FakeClock, SleepRecorder

API_KEY = "sk-test-paperz-not-a-real-key"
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
BAD = json.dumps({"primary_type": "method"})  # missing confidence -> ValidationError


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


def embed_response(texts: list[str]) -> httpx.Response:
    """A Mistral-shaped embeddings response: one 1024-dim vector per input text, deterministic per
    text (fill value derived from the text length) so cache-vs-fresh equality is checkable."""
    data = [
        {
            "object": "embedding",
            "index": i,
            "embedding": [(len(text) % 97 + 1) / 1000.0] * EMBEDDING_DIM,
        }
        for i, text in enumerate(texts)
    ]
    return httpx.Response(
        200,
        json={
            "object": "list",
            "model": "mistral-embed",
            "data": data,
            "usage": {"prompt_tokens": 4 * len(texts), "total_tokens": 4 * len(texts)},
        },
    )


class StaticReader:
    """A ``SettingsReader`` returning a fixed runtime settings object."""

    def __init__(self, runtime: LlmRuntimeSettings | None = None) -> None:
        self.runtime = runtime if runtime is not None else LlmRuntimeSettings(requests_per_s=1000.0)

    async def load(self) -> LlmRuntimeSettings:
        return self.runtime


class Harness:
    def __init__(
        self,
        *,
        runtime: LlmRuntimeSettings | None = None,
        api_base: str | None = None,
        with_key: bool = True,
        default_rate_per_s: float = 1000.0,
        **client_kwargs: Any,
    ) -> None:
        self.clock = FakeClock()
        self.sleeps = SleepRecorder(self.clock)
        self.cache = InMemoryLlmCacheRepo()
        self.usage = RecordingUsageRecorder()
        self.throttle = LlmThrottle(
            clock=self.clock, sleep=self.sleeps, default_rate_per_s=default_rate_per_s
        )
        settings_kwargs: dict[str, Any] = {"env": "test"}
        if with_key:
            settings_kwargs["mistral_api_key"] = SecretStr(API_KEY)
        if api_base is not None:
            settings_kwargs["llm_api_base"] = api_base
        settings = Settings(**settings_kwargs)
        self.client: LlmClient = LiteLlmClient(
            settings,
            StaticReader(runtime),
            cache=self.cache,
            usage=self.usage,
            throttle=self.throttle,
            sleep=self.sleeps,
            rng=lambda lo, hi: (lo + hi) / 2,  # deterministic "full jitter": mid interval
            clock=self.clock,
            **client_kwargs,
        )

    async def complete(
        self,
        *,
        task: LlmTask = LlmTask.CLASSIFY_TYPE,
        messages: list[LlmMessage] | None = None,
        prompt_version: str = "classify_type@v1",
        paper_id: uuid.UUID | None = None,
    ) -> Any:
        return await self.client.complete_structured(
            task=task,
            messages=MESSAGES if messages is None else messages,
            output_model=TypeAnswer,
            prompt_version=prompt_version,
            paper_id=paper_id,
        )

    async def embed(self, texts: list[str], *, paper_id: uuid.UUID | None = None) -> Any:
        return await self.client.embed(texts, paper_id=paper_id)


@pytest.fixture
def router() -> Any:
    with MockRouter(assert_all_mocked=True, assert_all_called=False) as mock_router:
        yield mock_router


@pytest.fixture(autouse=True)
def fresh_litellm_http_clients() -> Any:
    """litellm caches its httpx clients process-wide; pytest-asyncio gives every test a new event
    loop, and a client created in a previous test's loop can hang when reused. Drop the cache so
    each test builds its own client in its own loop."""
    import litellm
    from litellm.caching.llm_caching_handler import LLMClientCache

    litellm.in_memory_llm_clients_cache = LLMClientCache()
    yield
    litellm.in_memory_llm_clients_cache = LLMClientCache()


async def test_valid_structured_output_request_shape_usage_and_cache(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    harness = Harness()
    paper_id = uuid.uuid4()
    result = await harness.complete(paper_id=paper_id)

    assert result.output == TypeAnswer(primary_type="method", confidence=0.9)
    # One request, Mistral-shaped, with the JSON schema as response_format and the key as a
    # per-call api_key (Bearer header, never in the URL or cache key).
    assert len(route.calls) == 1
    request = route.calls.last.request
    assert request.url == CHAT_URL
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["model"] == "mistral-large-4"
    assert body["messages"] == [dict(m) for m in MESSAGES]
    assert body["response_format"]["type"] == "json_schema"
    # mistral-large-4 is a reasoning model: paperz asks for low effort (provider default spends
    # most output tokens on hidden reasoning).
    assert body["reasoning_effort"] == "low"
    assert body["response_format"]["json_schema"]["name"] == "TypeAnswer"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert (
        body["response_format"]["json_schema"]["schema"]["properties"]["primary_type"]["type"]
        == "string"
    )
    assert API_KEY not in str(request.url)

    # Usage: one row, LiteLLM's bundled price for mistral-large-4 ($0.70/$2.10 per MTok).
    assert result.usage.model == "mistral/mistral-large-4"
    assert (result.usage.input_tokens, result.usage.output_tokens) == (11, 7)
    expected_cost = 11 * 7e-7 + 7 * 2.1e-6
    assert result.usage.cost_usd is not None
    assert math.isclose(result.usage.cost_usd, expected_cost, rel_tol=1e-9)
    assert result.usage.cached is False
    assert len(harness.usage.records) == 1
    record = harness.usage.records[0]
    assert record.task is LlmTask.CLASSIFY_TYPE and record.paper_id == paper_id
    assert record.usage == result.usage
    # The output is cached under the sha256 key.
    assert len(harness.cache.entries) == 1
    key = next(iter(harness.cache.entries))
    assert len(key) == 64 and all(c in "0123456789abcdef" for c in key)


async def test_invalid_output_is_repaired_once_with_the_validation_error(
    router: MockRouter,
) -> None:
    route = router.post(CHAT_URL).mock(
        side_effect=[chat_response(BAD, 11, 7), chat_response(GOOD, 13, 9)]
    )
    harness = Harness()
    result = await harness.complete()

    assert result.output.primary_type == "method"
    assert len(route.calls) == 2
    second_body = json.loads(route.calls.last.request.content)
    roles = [m["role"] for m in second_body["messages"]]
    assert roles == ["system", "user", "assistant", "user"]
    assert second_body["messages"][2]["content"] == BAD
    assert "did not validate" in second_body["messages"][3]["content"]
    assert "confidence" in second_body["messages"][3]["content"]
    # Usage sums both provider answers; one usage row, one cache entry.
    assert (result.usage.input_tokens, result.usage.output_tokens) == (24, 16)
    assert len(harness.usage.records) == 1
    assert len(harness.cache.entries) == 1


async def test_invalid_output_twice_raises_llm_error(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=[chat_response(BAD), chat_response(BAD)])
    harness = Harness()
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    assert "failed validation twice" in str(exc_info.value)
    assert len(route.calls) == 2
    # The tokens were spent, so the usage row exists even though the call failed.
    assert len(harness.usage.records) == 1
    assert harness.usage.records[0].usage.input_tokens == 22
    assert harness.cache.entries == {}


async def test_429_with_retry_after_backs_off_then_succeeds(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(429, json={"detail": "rate limited"}, headers={"retry-after": "5"}),
            chat_response(GOOD),
        ]
    )
    harness = Harness()
    result = await harness.complete()
    assert result.output.confidence == 0.9
    assert len(route.calls) == 2
    # Retry-After (5 s) beat the computed backoff, so the client slept exactly 5 s (fake sleep).
    assert harness.sleeps.calls == [5.0]


async def test_outage_after_retry_budget_raises_llm_unavailable(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        side_effect=lambda request: httpx.Response(503, json={"detail": "overloaded"})
    )
    harness = Harness(max_attempts=3)
    with pytest.raises(LlmUnavailable) as exc_info:
        await harness.complete()
    exc = exc_info.value
    assert isinstance(exc, ServiceUnavailable)
    assert exc.retry_after_s == 30.0  # floor; no Retry-After was sent
    assert len(route.calls) == 3
    # Two backoff sleeps between the three attempts (mid-jitter: 0.5 s, 1.0 s).
    assert harness.sleeps.calls == [0.5, 1.0]
    assert harness.usage.records == []  # no 2xx ever answered


async def test_retry_after_header_drives_the_unavailable_delay(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(
        side_effect=lambda request: httpx.Response(
            429, json={"detail": "slow down"}, headers={"retry-after": "120"}
        )
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable) as exc_info:
        await harness.complete()
    assert exc_info.value.retry_after_s == 120.0


async def test_400_is_a_permanent_llm_error_without_retries(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(
        return_value=httpx.Response(400, json={"detail": "bad request: unknown parameter"})
    )
    harness = Harness(max_attempts=6)
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    assert "BadRequestError" in str(exc_info.value) or "400" in str(exc_info.value)
    assert len(route.calls) == 1  # no retry on 4xx
    assert harness.sleeps.calls == []


async def test_api_key_is_redacted_from_error_messages(router: MockRouter) -> None:
    # A provider that echoes the submitted key in the error body must not leak it.
    router.post(CHAT_URL).mock(
        return_value=httpx.Response(401, json={"detail": f"invalid key {API_KEY}"})
    )
    harness = Harness()
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    message = str(exc_info.value)
    assert API_KEY not in message
    assert "[redacted]" in message


async def test_cache_hit_makes_no_http_call_and_records_zero_cost(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    harness = Harness()
    first = await harness.complete(paper_id=uuid.uuid4())
    second = await harness.complete(paper_id=uuid.uuid4())

    assert len(route.calls) == 1  # second call served from the cache
    assert second.output == first.output
    assert second.usage.cached is True
    assert second.usage.cost_usd == 0.0
    assert (second.usage.input_tokens, second.usage.output_tokens) == (0, 0)
    assert len(harness.usage.records) == 2
    cached_record = harness.usage.records[1]
    assert cached_record.usage.cached is True and cached_record.usage.cost_usd == 0.0


async def test_cache_key_varies_with_prompt_version_and_messages(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    harness = Harness()
    await harness.complete(prompt_version="classify_type@v1")
    await harness.complete(prompt_version="classify_type@v2")
    await harness.complete(messages=[{"role": "user", "content": "other paper"}])
    assert len(route.calls) == 3
    assert len(harness.cache.entries) == 3


async def test_model_comes_from_settings_and_prices_override_cost(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    runtime = LlmRuntimeSettings(
        models={LlmTask.CLASSIFY_TYPE: "mistral/custom-9"},
        requests_per_s=1000.0,
        prices={"mistral/custom-9": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)},
    )
    harness = Harness(runtime=runtime)
    result = await harness.complete()
    custom_body = json.loads(route.calls.last.request.content)
    assert custom_body["model"] == "custom-9"
    assert "reasoning_effort" not in custom_body  # not a known reasoning model
    assert result.usage.model == "mistral/custom-9"
    # 11 input + 7 output tokens at $1/$2 per MTok.
    assert result.usage.cost_usd is not None
    assert math.isclose(result.usage.cost_usd, (11 * 1.0 + 7 * 2.0) / 1e6, rel_tol=1e-9)


async def test_unknown_model_without_price_override_has_no_cost(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    runtime = LlmRuntimeSettings(
        models={LlmTask.CLASSIFY_TYPE: "mistral/custom-9"}, requests_per_s=1000.0
    )
    harness = Harness(runtime=runtime)
    result = await harness.complete()
    assert result.usage.cost_usd is None


async def test_api_base_override_routes_to_the_mock(router: MockRouter) -> None:
    route = router.post("http://mock-llm:8099/llm/v1/chat/completions").mock(
        side_effect=lambda request: chat_response(GOOD)
    )
    # No "/v1" suffix: litellm appends it (ensure_api_route), landing on .../llm/v1/... anyway.
    harness = Harness(api_base="http://mock-llm:8099/llm")
    result = await harness.complete()
    assert result.output.primary_type == "method"
    assert len(route.calls) == 1
    assert str(route.calls.last.request.url) == "http://mock-llm:8099/llm/v1/chat/completions"


async def test_missing_credentials_raise_llm_error() -> None:
    harness = Harness(with_key=False)
    with pytest.raises(LlmError, match="no LLM credentials"):
        await harness.complete()


async def test_embeddings_are_batched_cached_and_recorded(router: MockRouter) -> None:
    def embed_handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        return embed_response(texts)

    route = router.post(EMBED_URL).mock(side_effect=embed_handler)
    harness = Harness(embed_batch_size=2)
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]
    result = await harness.embed(texts, paper_id=uuid.uuid4())

    assert len(result.vectors) == 5
    assert all(len(v) == EMBEDDING_DIM for v in result.vectors)
    # 5 texts / batch size 2 -> 3 POSTs with 2, 2, 1 inputs.
    assert len(route.calls) == 3
    batch_sizes = [len(json.loads(call.request.content)["input"]) for call in route.calls]
    assert batch_sizes == [2, 2, 1]
    assert json.loads(route.calls.last.request.content)["model"] == "mistral-embed"
    # Vectors keep the input order and are deterministic per text.
    assert [v[0] for v in result.vectors] == [0.002, 0.003, 0.004, 0.005, 0.006]
    assert all(v == [v[0]] * EMBEDDING_DIM for v in result.vectors)
    # One usage row for the whole embed() call, priced as an embedding call.
    assert len(harness.usage.records) == 1
    record = harness.usage.records[0]
    assert record.task is LlmTask.EMBED
    assert record.usage.model == "mistral/mistral-embed"
    assert record.usage.input_tokens == 4 * 5
    assert record.usage.cached is False
    assert record.usage.cost_usd is not None
    assert math.isclose(record.usage.cost_usd, 20 * 1e-7, rel_tol=1e-6)
    # Every text is cached individually.
    assert len(harness.cache.entries) == 5

    # Embedding the same texts again: no HTTP, one cached=True / cost-0 usage row.
    again = await harness.embed(texts)
    assert len(route.calls) == 3
    assert again.vectors == result.vectors
    assert again.usage.cached is True and again.usage.cost_usd == 0.0
    assert harness.usage.records[-1].usage.cached is True

    # A mixed call only fetches the missing texts.
    mixed = await harness.embed(["a", "f"])
    assert len(route.calls) == 4
    assert json.loads(route.calls.last.request.content)["input"] == ["f"]
    assert mixed.vectors[0] == result.vectors[0]
    assert harness.usage.records[-1].usage.cached is False


async def test_embedding_dimension_mismatch_is_an_llm_error(router: MockRouter) -> None:
    router.post(EMBED_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "object": "list",
                "model": "mistral-embed",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1] * 512}],
                "usage": {"prompt_tokens": 4, "total_tokens": 4},
            },
        )
    )
    harness = Harness()
    with pytest.raises(LlmError, match="512-dimensional"):
        await harness.embed(["a"])


async def test_max_parallel_caps_concurrent_provider_calls(router: MockRouter) -> None:
    active = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        return chat_response(GOOD)

    router.post(CHAT_URL).mock(side_effect=handler)
    runtime = LlmRuntimeSettings(max_parallel=2, requests_per_s=1000.0)
    harness = Harness(runtime=runtime)
    # Distinct messages per call so none of them is a cache hit / single-flight waiter.
    results = await asyncio.gather(
        *[harness.complete(messages=[{"role": "user", "content": f"paper {i}"}]) for i in range(5)]
    )
    assert all(r.output.primary_type == "method" for r in results)
    assert peak == 2


async def test_requests_per_s_bucket_throttles_calls(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    # RPS 2 -> burst 2: the first two calls are immediate, the third waits ~0.5 s. Each call
    # uses different messages so none of them is a cache hit.
    harness = Harness(
        runtime=LlmRuntimeSettings(max_parallel=4, requests_per_s=2.0), default_rate_per_s=2.0
    )
    await harness.complete(messages=[{"role": "user", "content": "paper 1"}])
    await harness.complete(messages=[{"role": "user", "content": "paper 2"}])
    assert harness.sleeps.calls == []
    await harness.complete(messages=[{"role": "user", "content": "paper 3"}])
    assert len(harness.sleeps.calls) == 1
    assert math.isclose(harness.sleeps.calls[0], 0.5, abs_tol=1e-3)


# --- review-round regressions (single-flight, index mapping, one attempt, zero-token,
#     partial-outage usage, scrubbed cause chain) ---


async def test_concurrent_identical_calls_are_single_flight(router: MockRouter) -> None:
    route = router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD))
    harness = Harness()
    first, second = await asyncio.gather(harness.complete(), harness.complete())
    assert len(route.calls) == 1
    assert first.output == second.output
    assert second.usage.cached is False  # the shared call is a real call, not a cache hit


async def test_error_cause_chain_does_not_leak_the_key(router: MockRouter) -> None:
    import traceback

    router.post(CHAT_URL).mock(
        return_value=httpx.Response(401, json={"detail": f"invalid key {API_KEY}"})
    )
    harness = Harness()
    with pytest.raises(LlmError) as exc_info:
        await harness.complete()
    full = "".join(traceback.format_exception(exc_info.value))
    assert API_KEY not in full
    assert "[redacted]" in str(exc_info.value)


async def test_zero_token_2xx_response_still_returns(router: MockRouter) -> None:
    router.post(CHAT_URL).mock(side_effect=lambda request: chat_response(GOOD, 0, 0))
    harness = Harness()
    result = await harness.complete()
    assert result.output.confidence == 0.9
    assert result.usage.cached is False
    assert (result.usage.input_tokens, result.usage.output_tokens) == (0, 0)
    assert len(harness.usage.records) == 1  # a 2xx is a call even with zero tokens


async def test_one_embed_attempt_costs_one_http_request(router: MockRouter) -> None:
    """One retry policy: litellm's own retries are off on the embedding path too
    (DEFAULT_MAX_RETRIES=0), so a 503 costs exactly one request per client attempt."""
    route = router.post(EMBED_URL).mock(
        side_effect=lambda request: httpx.Response(503, json={"detail": "overloaded"})
    )
    harness = Harness(max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.embed(["a"])
    assert len(route.calls) == 2


async def test_out_of_order_embedding_data_is_mapped_by_index(router: MockRouter) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        texts = json.loads(request.content)["input"]
        data = [
            {"object": "embedding", "index": i, "embedding": [float(i + 1)] * EMBEDDING_DIM}
            for i in range(len(texts))
        ]
        data.reverse()  # provider order != request order
        return httpx.Response(
            200,
            json={
                "object": "list",
                "model": "mistral-embed",
                "data": data,
                "usage": {"prompt_tokens": 4 * len(texts), "total_tokens": 4 * len(texts)},
            },
        )

    route = router.post(EMBED_URL).mock(side_effect=handler)
    harness = Harness(embed_batch_size=8)
    result = await harness.embed(["aa", "bb", "ccc"])
    assert len(route.calls) == 1
    assert [v[0] for v in result.vectors] == [1.0, 2.0, 3.0]  # by index, not by position
    again = await harness.embed(["aa"])
    assert len(route.calls) == 1  # cache hit, and the cached vector is aa's own
    assert again.vectors[0][0] == 1.0


async def test_embed_partial_outage_still_records_spent_usage(router: MockRouter) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return embed_response(json.loads(request.content)["input"])
        return httpx.Response(503, json={"detail": "overloaded"})

    router.post(EMBED_URL).mock(side_effect=handler)
    harness = Harness(embed_batch_size=2, max_attempts=2)
    with pytest.raises(LlmUnavailable):
        await harness.embed(["a", "bb", "ccc"])
    assert calls["n"] >= 3
    assert harness.usage.records, "tokens spent on the 2xx batch were never recorded"
    assert harness.usage.records[0].usage.input_tokens == 4 * 2
