"""test: abstract-basis classification calls are recorded in ``llm_usage`` like any other
``classify_type`` call.

The pdf_search hook's LLM call goes through the production :class:`~paperz.llm.LiteLlmClient`
(over LiteLLM), here against a respx-mocked, Mistral-shaped endpoint with a session-bound usage
recorder, so the ``llm_usage`` row (task, model, tokens, paper id) is asserted at the DB level.
No live network, no real key (a fake test key, as in ``test_llm_client.py``).
"""

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from respx.router import MockRouter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import InMemoryLlmCacheRepo
from paperz.contracts.llm import LlmClient, LlmUsage
from paperz.core.settings import Settings
from paperz.llm.client import LiteLlmClient
from paperz.llm.defaults import ensure_defaults
from paperz.llm.settings import LlmRuntimeSettings
from paperz.llm.throttle import LlmThrottle
from paperz.models.llm import LlmUsage as LlmUsageRow
from paperz.pipeline.steps.analyze.currency import basis_of_prompt_version
from paperz.schemas.analysis import ClassificationBasis
from tests.fixture_support import FakeClock, SleepRecorder
from tests.test_abstract_basis_support import (
    build_substep,
    make_analysis_ctx,
    make_needs_pdf_paper,
)

pytestmark = pytest.mark.db

API_KEY = "sk-test-paperz-not-a-real-key"
CHAT_URL = "https://api.mistral.ai/v1/chat/completions"

GOOD_CLASSIFY = json.dumps(
    {
        "primary_type": "opinion",
        "secondary_types": [],
        "confidence": 0.7,
        "rationale": "The abstract argues a position about the role of RNNs in neuroscience.",
    }
)


def chat_response(
    content: str, prompt_tokens: int = 11, completion_tokens: int = 7
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chat-u2",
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


class SessionUsageRecorder:
    """A ``UsageRecorder`` writing ``llm_usage`` rows into the test's own session (so the row is
    visible inside the rolled-back transaction and satisfies the ``paper_id`` FK)."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self, *, task: LlmTask, usage: LlmUsage, paper_id: Any = None, label_id: Any = None
    ) -> None:
        self._session.add(
            LlmUsageRow(
                task=task,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=None,
                cached=usage.cached,
                paper_id=paper_id,
            )
        )


@pytest.fixture
def router() -> Any:
    with MockRouter(assert_all_mocked=True, assert_all_called=False) as mock_router:
        yield mock_router


@pytest.fixture(autouse=True)
def fresh_litellm_http_clients() -> Any:
    """litellm caches its httpx clients process-wide; drop the cache so each test builds its own
    client in its own event loop (same as ``test_llm_client.py``)."""
    import litellm
    from litellm.caching.llm_caching_handler import LLMClientCache

    litellm.in_memory_llm_clients_cache = LLMClientCache()
    yield
    litellm.in_memory_llm_clients_cache = LLMClientCache()


async def test_abstract_classification_call_is_recorded_in_llm_usage(
    db_session: AsyncSession, router: MockRouter
) -> None:
    await ensure_defaults(db_session)
    paper = await make_needs_pdf_paper(db_session)

    clock = FakeClock()
    sleeps = SleepRecorder(clock)
    settings = Settings(env="test", mistral_api_key=SecretStr(API_KEY))
    client: LlmClient = LiteLlmClient(
        settings,
        StaticReader(),
        cache=InMemoryLlmCacheRepo(),
        usage=SessionUsageRecorder(db_session),
        throttle=LlmThrottle(clock=clock, sleep=sleeps, default_rate_per_s=1000.0),
        clock=clock,
        sleep=sleeps,
        rng=lambda lo, hi: (lo + hi) / 2,
    )
    router.post(CHAT_URL).mock(return_value=chat_response(GOOD_CLASSIFY))

    substep = await build_substep(db_session)
    await substep.run_from_abstract(make_analysis_ctx(db_session, paper.id, client))

    # The classification row was written with the abstract basis...
    from paperz.pipeline.steps.analyze.common import llm_classification

    row = await llm_classification(db_session, paper.id)
    assert row is not None
    assert basis_of_prompt_version(row.prompt_version) is ClassificationBasis.ABSTRACT
    assert row.model == "mistral/mistral-large-4"
    # ...and the call is in llm_usage like any other classify_type call (task, model, tokens,
    # paper id — cache hits included, this one was not cached).
    usage_rows = (
        (await db_session.execute(select(LlmUsageRow).where(LlmUsageRow.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(usage_rows) == 1
    usage = usage_rows[0]
    assert usage.task == LlmTask.CLASSIFY_TYPE
    assert usage.model == "mistral/mistral-large-4"
    assert usage.input_tokens > 0 and usage.output_tokens > 0
    assert usage.cached is False
