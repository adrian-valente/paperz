"""Tests for the non-HTTP parts of ``paperz.llm`` (T16): prompt rendering, cache keys, cost,
redaction, the in-process throttle, and the ``settings``-table reader.

No live network, no real LLM key, no real waiting: the throttle and clocks use the fake
clock/recording sleep from ``tests.fixture_support``.
"""

import asyncio
import logging
import math
import os
from collections.abc import AsyncIterator
from typing import Any

import pytest
from jinja2 import UndefinedError
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.fakes import InMemoryPromptRepo
from paperz.contracts.llm import (
    DEFAULT_EMBED_MODEL,
    DEFAULT_LLM_MODEL,
    LlmMessage,
    PromptTemplate,
)
from paperz.llm.cache import chat_cache_key, embed_cache_key
from paperz.llm.cost import cost_usd
from paperz.llm.prompts import load_and_render, prompt_version, render_prompt
from paperz.llm.redaction import (
    RedactSecretsLogFilter,
    SecretScrubber,
    install_log_redaction,
)
from paperz.llm.settings import (
    DEFAULT_MAX_PARALLEL,
    DEFAULT_REQUESTS_PER_S,
    DbSettingsReader,
    LlmRuntimeSettings,
    ModelPrice,
)
from paperz.llm.throttle import LlmThrottle, ParallelGate, TokenBucket, provider_of
from paperz.models.ops import Setting
from tests.fixture_support import FakeClock, SleepRecorder

MESSAGES: list[LlmMessage] = [{"role": "user", "content": "classify this paper"}]


class TypeAnswer(BaseModel):
    primary_type: str
    confidence: float


class OtherAnswer(BaseModel):
    note: str


# --- prompt rendering -----------------------------------------------------------


def test_render_prompt_renders_system_and_user_with_variables() -> None:
    template = PromptTemplate(
        task=LlmTask.CLASSIFY_TYPE,
        version=3,
        system="You classify papers. Types: {{ types }}.",
        user="Paper: {{ title }}",
    )
    messages = render_prompt(template, types="method, review", title="BERT")
    assert messages == [
        {"role": "system", "content": "You classify papers. Types: method, review."},
        {"role": "user", "content": "Paper: BERT"},
    ]


def test_render_prompt_omits_blank_system() -> None:
    template = PromptTemplate(task=LlmTask.SUMMARIZE, version=1, system="   ", user="Sum {{ n }}")
    assert render_prompt(template, n=5) == [{"role": "user", "content": "Sum 5"}]


def test_render_prompt_missing_variable_raises_strict_undefined() -> None:
    template = PromptTemplate(task=LlmTask.SUMMARIZE, version=1, system="s", user="Hi {{ name }}")
    with pytest.raises(UndefinedError):
        render_prompt(template)


def test_render_prompt_does_not_autoescape() -> None:
    template = PromptTemplate(task=LlmTask.SUMMARIZE, version=1, system="  ", user="{{ x }}")
    (message,) = render_prompt(template, x="<b>&amp;</b>")
    assert message["content"] == "<b>&amp;</b>"


def test_prompt_version_includes_task_template_and_taxonomy_versions() -> None:
    template = PromptTemplate(task=LlmTask.CLASSIFY_TYPE, version=3, system="s", user="u")
    assert prompt_version(LlmTask.CLASSIFY_TYPE, template) == "classify_type@v3"
    versioned = prompt_version(
        LlmTask.CLASSIFY_TYPE, template, {"paper_types": 7, "citation_types": 2}
    )
    assert versioned == "classify_type@v3|citation_types@v2|paper_types@v7"


async def test_load_and_render_uses_active_template_and_returns_version() -> None:
    template = PromptTemplate(task=LlmTask.EXTRACT_ARTIFACTS, version=2, system="s", user="{{ t }}")
    prompts = InMemoryPromptRepo([template])
    messages, version = await load_and_render(
        prompts, LlmTask.EXTRACT_ARTIFACTS, taxonomy_versions={"paper_types": 1}, t="x"
    )
    assert messages == [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}]
    assert version == "extract_artifacts@v2|paper_types@v1"


# --- cache keys ------------------------------------------------------------------


def test_chat_cache_key_is_stable_and_covers_every_input() -> None:
    def key_for(
        *,
        task: LlmTask = LlmTask.CLASSIFY_TYPE,
        model: str = "mistral/mistral-large-4",
        version: str = "classify_type@v3",
        messages: list[LlmMessage] = MESSAGES,
        output_model: type[BaseModel] = TypeAnswer,
    ) -> str:
        return chat_cache_key(
            task=task,
            model=model,
            prompt_version=version,
            messages=messages,
            output_model=output_model,
        )

    key = key_for()
    assert key == key_for()
    assert key != key_for(version="classify_type@v4")
    assert key != key_for(model="mistral/other")
    assert key != key_for(task=LlmTask.SUMMARIZE)
    assert key != key_for(messages=[{"role": "user", "content": "other"}])
    assert key != key_for(output_model=OtherAnswer)


def test_embed_cache_key_depends_on_model_and_text() -> None:
    assert embed_cache_key(model="mistral/mistral-embed", text="a") == embed_cache_key(
        model="mistral/mistral-embed", text="a"
    )
    assert embed_cache_key(model="mistral/mistral-embed", text="a") != embed_cache_key(
        model="mistral/mistral-embed", text="b"
    )
    assert embed_cache_key(model="mistral/mistral-embed", text="a") != embed_cache_key(
        model="other/model", text="a"
    )


# --- cost ------------------------------------------------------------------------


def test_cost_usd_uses_litellm_bundled_prices() -> None:
    # mistral/mistral-large-4: $0.70 / $2.10 per million input / output tokens.
    cost = cost_usd(
        model="mistral/mistral-large-4", input_tokens=1_000_000, output_tokens=1_000_000, prices={}
    )
    assert cost is not None and math.isclose(cost, 0.70 + 2.10, rel_tol=1e-9)
    embed_cost = cost_usd(
        model="mistral/mistral-embed",
        input_tokens=1_000_000,
        output_tokens=0,
        prices={},
        call_type="embedding",
    )
    assert embed_cost is not None and math.isclose(embed_cost, 0.10, rel_tol=1e-6)


def test_cost_usd_unknown_model_is_none_and_prices_override_wins() -> None:
    assert (
        cost_usd(model="mistral/not-a-real-model", input_tokens=10, output_tokens=5, prices={})
        is None
    )
    override = {"mistral/not-a-real-model": ModelPrice(input_per_mtok=1.0, output_per_mtok=2.0)}
    cost = cost_usd(
        model="mistral/not-a-real-model",
        input_tokens=1_000_000,
        output_tokens=1_000_000,
        prices=override,
    )
    assert cost is not None and math.isclose(cost, 3.0, rel_tol=1e-9)
    # The override also wins for a model LiteLLM knows.
    cost = cost_usd(
        model="mistral/mistral-large-4",
        input_tokens=1_000_000,
        output_tokens=0,
        prices={"mistral/mistral-large-4": ModelPrice(input_per_mtok=5.0, output_per_mtok=0.0)},
    )
    assert cost is not None and math.isclose(cost, 5.0, rel_tol=1e-9)


# --- redaction -------------------------------------------------------------------


def test_secret_scrubber_replaces_key() -> None:
    scrubber = SecretScrubber(["sk-abc", None, ""])
    assert scrubber.scrub("error for sk-abc happened") == "error for [redacted] happened"
    assert scrubber.scrub("nothing") == "nothing"


def test_log_filter_scrubs_message_and_args() -> None:
    scrubber = SecretScrubber(["sk-abc"])
    log_filter = RedactSecretsLogFilter(scrubber)
    record = logging.LogRecord("n", logging.INFO, __file__, 1, "key is %s", ("sk-abc",), None)
    assert log_filter.filter(record)
    assert record.getMessage() == "key is [redacted]"
    assert record.args is None


def test_install_log_redaction_is_idempotent_per_logger() -> None:
    logger = logging.getLogger("paperz.test-redaction")
    logger.filters.clear()
    install_log_redaction(["sk-xyz"], logger_names=["paperz.test-redaction"])
    install_log_redaction(["sk-xyz"], logger_names=["paperz.test-redaction"])
    assert sum(isinstance(f, RedactSecretsLogFilter) for f in logger.filters) == 1
    logger.filters.clear()


# --- throttle --------------------------------------------------------------------


def test_provider_of() -> None:
    assert provider_of("mistral/mistral-large-4") == "mistral"
    assert provider_of("openai/gpt-x") == "openai"
    assert provider_of("plainmodel") == "plainmodel"


async def test_token_bucket_refills_at_rate() -> None:
    clock = FakeClock()
    sleeps = SleepRecorder(clock)
    bucket = TokenBucket(2.0, burst=2, clock=clock, sleep=sleeps)
    await bucket.acquire()
    await bucket.acquire()
    assert sleeps.calls == []  # burst covered the first two
    await bucket.acquire()  # waits (1 - 0) / 2 = 0.5 s
    assert len(sleeps.calls) == 1
    assert math.isclose(sleeps.calls[0], 0.5, abs_tol=1e-3)
    await bucket.acquire()  # another 0.5 s
    assert len(sleeps.calls) == 2


async def test_token_bucket_set_rate_clamps_tokens_and_capacity() -> None:
    clock = FakeClock()
    sleeps = SleepRecorder(clock)
    bucket = TokenBucket(100.0, clock=clock, sleep=sleeps)  # burst 100, full
    bucket.set_rate(2.0)
    assert bucket.burst == 2.0
    await bucket.acquire()
    await bucket.acquire()
    assert sleeps.calls == []
    await bucket.acquire()
    assert sleeps.calls and math.isclose(sleeps.calls[0], 0.5, abs_tol=1e-3)


async def test_parallel_gate_caps_and_resizes() -> None:
    gate = ParallelGate(2)
    active = 0
    peak = 0

    async def hold() -> None:
        nonlocal active, peak
        async with gate.slot():
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1

    await asyncio.gather(*[hold() for _ in range(6)])
    assert peak == 2
    await gate.set_limit(3)
    await asyncio.gather(*[hold() for _ in range(6)])
    assert peak == 3


async def test_llm_throttle_slot_applies_runtime_limits() -> None:
    clock = FakeClock()
    sleeps = SleepRecorder(clock)
    throttle = LlmThrottle(clock=clock, sleep=sleeps, default_rate_per_s=1000.0)
    runtime = LlmRuntimeSettings(max_parallel=1, requests_per_s=1000.0)
    async with throttle.slot(
        "mistral", max_parallel=runtime.max_parallel, requests_per_s=runtime.requests_per_s
    ):
        assert throttle.gate("mistral").limit == 1
    runtime2 = LlmRuntimeSettings(max_parallel=5, requests_per_s=1000.0)
    async with throttle.slot(
        "mistral", max_parallel=runtime2.max_parallel, requests_per_s=runtime2.requests_per_s
    ):
        assert throttle.gate("mistral").limit == 5
    # A different provider gets its own gate.
    async with throttle.slot("openai", max_parallel=2, requests_per_s=1000.0):
        assert throttle.gate("openai").limit == 2
        assert throttle.gate("mistral").limit == 5


# --- settings reader --------------------------------------------------------------


def test_runtime_settings_defaults() -> None:
    runtime = LlmRuntimeSettings()
    assert runtime.model_for(LlmTask.CLASSIFY_TYPE) == DEFAULT_LLM_MODEL
    assert runtime.model_for(LlmTask.EMBED) == DEFAULT_EMBED_MODEL
    assert runtime.max_parallel == DEFAULT_MAX_PARALLEL
    assert runtime.requests_per_s == DEFAULT_REQUESTS_PER_S
    assert runtime.prices == {}


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg_settings() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A real sessionmaker to the test database; the LLM setting rows are snapshotted and
    restored around each test (the reader runs its own committed transactions, so the
    rolled-back ``db_session`` fixture cannot be used, and the seeded ``llm.*`` rows that
    migration 0007 installs must survive for other tests)."""
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def snapshot() -> list[tuple[SettingKey, Any]]:
        async with sessionmaker.begin() as session:
            return [
                (row.key, row.value)
                for row in (
                    await session.execute(
                        select(Setting).where(Setting.key.in_(DbSettingsReader.KEYS))
                    )
                ).scalars()
            ]

    async def restore(rows: list[tuple[SettingKey, Any]]) -> None:
        async with sessionmaker.begin() as session:
            await session.execute(delete(Setting).where(Setting.key.in_(DbSettingsReader.KEYS)))
            for key, value in rows:
                session.add(Setting(key=key, value=value))

    saved = await snapshot()
    async with sessionmaker.begin() as session:
        await session.execute(delete(Setting).where(Setting.key.in_(DbSettingsReader.KEYS)))
    yield sessionmaker
    await restore(saved)
    await engine.dispose()


@pytest.mark.db
async def test_db_settings_reader_empty_table_gives_defaults(
    pg_settings: async_sessionmaker[AsyncSession],
) -> None:
    runtime = await DbSettingsReader(pg_settings).load()
    assert runtime == LlmRuntimeSettings()


@pytest.mark.db
async def test_db_settings_reader_reads_llm_keys(
    pg_settings: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_settings.begin() as session:
        session.add(
            Setting(key=SettingKey.LLM_MODELS, value={"summarize": "mistral/small", "bogus": "x"})
        )
        session.add(Setting(key=SettingKey.LLM_MAX_PARALLEL, value=2))
        session.add(Setting(key=SettingKey.LLM_REQUESTS_PER_S, value=0.5))
        session.add(
            Setting(
                key=SettingKey.LLM_PRICES,
                value={"mistral/custom": {"input_per_mtok": 1.0, "output_per_mtok": 2.0}},
            )
        )
    runtime = await DbSettingsReader(pg_settings).load()
    assert runtime.models == {LlmTask.SUMMARIZE: "mistral/small"}
    assert runtime.max_parallel == 2
    assert runtime.requests_per_s == 0.5
    assert runtime.prices == {"mistral/custom": ModelPrice(1.0, 2.0)}
    assert runtime.model_for(LlmTask.SUMMARIZE) == "mistral/small"
    assert runtime.model_for(LlmTask.CLASSIFY_TYPE) == DEFAULT_LLM_MODEL
    assert runtime.model_for(LlmTask.EMBED) == DEFAULT_EMBED_MODEL


@pytest.mark.db
async def test_db_settings_reader_falls_back_on_bad_values(
    pg_settings: async_sessionmaker[AsyncSession],
) -> None:
    async with pg_settings.begin() as session:
        session.add(Setting(key=SettingKey.LLM_MODELS, value="not-a-dict"))
        session.add(Setting(key=SettingKey.LLM_MAX_PARALLEL, value="four"))
        session.add(Setting(key=SettingKey.LLM_REQUESTS_PER_S, value=-3))
        session.add(Setting(key=SettingKey.LLM_PRICES, value={"m": {"input_per_mtok": "x"}}))
    runtime = await DbSettingsReader(pg_settings).load()
    assert runtime.models == {}
    assert runtime.max_parallel == DEFAULT_MAX_PARALLEL
    assert runtime.requests_per_s == DEFAULT_REQUESTS_PER_S
    assert runtime.prices == {}


def test_log_filter_tolerates_exc_info_false() -> None:
    """``logger.log(..., exc_info=False)`` puts the plain bool ``False`` on ``record.exc_info``
    (procrastinate's worker does exactly this when logging a job outcome); the filter must not
    index it like a tuple — that crashed the logging call and left the job unfinished."""
    scrubber = SecretScrubber(["sk-abc"])
    log_filter = RedactSecretsLogFilter(scrubber)
    record = logging.LogRecord("n", logging.INFO, __file__, 1, "plain message", None, None)
    record.exc_info = False  # type: ignore[assignment]  # runtime allows the bool
    assert log_filter.filter(record) is True
    assert record.getMessage() == "plain message"
