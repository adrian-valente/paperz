"""Tests for the Postgres LLM repos in ``paperz.llm.pg_repos`` (T16 part A) against T14's tables
(``prompt_templates`` / ``llm_cache`` / ``llm_usage`` in ``paperz.models.llm``).

Marked ``db``: they need the worktree's migrated test database (``make test`` sets
``PAPERZ_DATABASE_URL``). Like ``test_source_repos.py`` they use a real sessionmaker (the repos
run their own committed transactions) and clean the three tables around each test.
"""

import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import LlmTask
from paperz.contracts.llm import LlmCacheRepo, LlmUsage, PromptRepo, UsageRecorder
from paperz.core.settings import Settings
from paperz.llm.client import LiteLlmClient, build_llm_client, create_llm_client
from paperz.llm.defaults import ensure_defaults
from paperz.llm.pg_repos import PgLlmCacheRepo, PgPromptRepo, PgUsageRecorder
from paperz.llm.settings import DbSettingsReader
from paperz.models.llm import LlmCache
from paperz.models.llm import LlmUsage as LlmUsageRow
from paperz.models.llm import PromptTemplate as PromptTemplateRow
from paperz.models.papers import Paper

pytestmark = pytest.mark.db


def _db_url() -> str:
    url = os.environ.get("PAPERZ_DATABASE_URL")
    assert url is not None, "PAPERZ_DATABASE_URL must be set (run `make test`)"
    return url


@pytest.fixture
async def pg() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(_db_url(), poolclass=NullPool)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)

    async def clean() -> None:
        async with sessionmaker.begin() as session:
            await session.execute(delete(LlmUsageRow))
            await session.execute(delete(LlmCache))
            await session.execute(delete(PromptTemplateRow))
            # Papers created by these tests (llm_usage.paper_id references papers).
            await session.execute(delete(Paper).where(Paper.title == "A test paper"))

    await clean()
    yield sessionmaker
    await clean()
    # The cleanup deletes committed prompt_templates rows, including migration 0008's seeds that
    # other tests rely on: put the defaults back.
    async with sessionmaker.begin() as session:
        await ensure_defaults(session)
    await engine.dispose()


def _usage(**kwargs: object) -> LlmUsage:
    base: dict[str, object] = {
        "model": "mistral/mistral-large-4",
        "input_tokens": 11,
        "output_tokens": 7,
        "cost_usd": 0.00175,
    }
    base.update(kwargs)
    return LlmUsage(**base)  # type: ignore[arg-type]


# --- PgLlmCacheRepo ---------------------------------------------------------------


async def test_cache_set_with_context_then_get_roundtrips(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    cache: LlmCacheRepo = PgLlmCacheRepo(pg)  # protocol conformance is checked by mypy
    assert await cache.get("k1") is None
    await cache.set("k1", {"primary_type": "method"}, _usage())
    assert await cache.get("k1") == {"primary_type": "method"}


async def test_cache_set_with_context_stores_task_model_prompt_version_and_usage(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgLlmCacheRepo(pg)
    await repo.set_with_context(
        key="k2",
        task=LlmTask.CLASSIFY_TYPE,
        model="mistral/mistral-large-4",
        prompt_version="classify_type@v3|paper_types@v7",
        output={"primary_type": "method", "confidence": 0.9},
        usage=_usage(),
    )
    async with pg.begin() as session:
        row = (await session.execute(select(LlmCache).where(LlmCache.key == "k2"))).scalar_one()
    from decimal import Decimal

    assert row.task is LlmTask.CLASSIFY_TYPE
    assert row.model == "mistral/mistral-large-4"
    assert row.prompt_version == "classify_type@v3|paper_types@v7"
    assert row.output == {"primary_type": "method", "confidence": 0.9}
    assert (row.input_tokens, row.output_tokens) == (11, 7)
    assert row.cost_usd == Decimal("0.00175")
    assert row.created_at is not None


async def test_cache_set_upserts_on_conflict(pg: async_sessionmaker[AsyncSession]) -> None:
    repo = PgLlmCacheRepo(pg)
    await repo.set_with_context(
        key="k3",
        task=LlmTask.SUMMARIZE,
        model="mistral/mistral-large-4",
        prompt_version="summarize@v1",
        output={"tldr": "first"},
        usage=_usage(input_tokens=1),
    )
    await repo.set_with_context(
        key="k3",
        task=LlmTask.SUMMARIZE,
        model="mistral/mistral-large-4",
        prompt_version="summarize@v2",
        output={"tldr": "second"},
        usage=_usage(input_tokens=2),
    )
    assert await repo.get("k3") == {"tldr": "second"}
    async with pg.begin() as session:
        rows = (await session.execute(select(LlmCache).where(LlmCache.key == "k3"))).scalars().all()
    assert len(rows) == 1
    assert rows[0].prompt_version == "summarize@v2" and rows[0].input_tokens == 2


async def test_cache_set_without_context_stores_embed_defaults(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    repo = PgLlmCacheRepo(pg)
    await repo.set(
        "k4", {"vector": [0.1, 0.2]}, _usage(model="mistral/mistral-embed", cost_usd=None)
    )
    assert await repo.get("k4") == {"vector": [0.1, 0.2]}
    async with pg.begin() as session:
        row = (await session.execute(select(LlmCache).where(LlmCache.key == "k4"))).scalar_one()
    assert row.model == "mistral/mistral-embed" and row.cost_usd is None


# --- PgUsageRecorder ---------------------------------------------------------------


async def test_usage_recorder_writes_one_row_per_call(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    recorder: UsageRecorder = PgUsageRecorder(pg)  # protocol conformance is checked by mypy
    from decimal import Decimal

    async with pg.begin() as session:
        paper = Paper(title="A test paper")  # all other columns have defaults
        session.add(paper)
        await session.flush()
        paper_id = paper.id
    await recorder.record(task=LlmTask.CLASSIFY_TYPE, usage=_usage(), paper_id=paper_id)
    await recorder.record(
        task=LlmTask.EMBED,
        usage=_usage(
            model="mistral/mistral-embed",
            input_tokens=0,
            output_tokens=0,
            cost_usd=0.0,
            cached=True,
        ),
    )
    async with pg.begin() as session:
        rows = (await session.execute(select(LlmUsageRow))).scalars().all()
    assert len(rows) == 2
    by_task = {row.task: row for row in rows}
    chat, embed = by_task[LlmTask.CLASSIFY_TYPE], by_task[LlmTask.EMBED]
    assert chat.task is LlmTask.CLASSIFY_TYPE
    assert chat.model == "mistral/mistral-large-4"
    assert (chat.input_tokens, chat.output_tokens) == (11, 7)
    assert chat.cost_usd == Decimal("0.00175")
    assert chat.cached is False and chat.paper_id == paper_id
    assert embed.task is LlmTask.EMBED and embed.cached is True and embed.cost_usd == Decimal("0")
    assert embed.paper_id is None


# --- PgPromptRepo ------------------------------------------------------------------


async def _seed_template(
    pg: async_sessionmaker[AsyncSession],
    *,
    task: LlmTask = LlmTask.CLASSIFY_TYPE,
    version: int = 1,
    active: bool = True,
    system: str = "sys",
    user: str = "user",
) -> None:
    async with pg.begin() as session:
        session.add(
            PromptTemplateRow(task=task, version=version, system=system, user=user, active=active)
        )


async def test_prompt_repo_returns_the_active_row_with_its_version(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    prompts: PromptRepo = PgPromptRepo(pg)  # protocol conformance is checked by mypy
    await _seed_template(pg, version=1, active=False, system="old")
    await _seed_template(pg, version=2, active=True, system="new sys", user="new user")
    template = await prompts.active(LlmTask.CLASSIFY_TYPE)
    assert template.task is LlmTask.CLASSIFY_TYPE
    assert template.version == 2
    assert template.system == "new sys" and template.user == "new user"


async def test_prompt_repo_missing_active_row_raises_lookup(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    prompts = PgPromptRepo(pg)
    await _seed_template(pg, task=LlmTask.SUMMARIZE, version=1, active=False)
    with pytest.raises(LookupError):
        await prompts.active(LlmTask.SUMMARIZE)
    with pytest.raises(LookupError):
        await prompts.active(LlmTask.EXTRACT_ARTIFACTS)


# --- factories ---------------------------------------------------------------------


async def test_build_llm_client_defaults_to_pg_repos(pg: async_sessionmaker[AsyncSession]) -> None:
    from paperz.contracts.fakes import InMemoryLlmCacheRepo, RecordingUsageRecorder

    settings = Settings(env="test", database_url=_db_url())
    client = build_llm_client(settings, pg)
    assert isinstance(client, LiteLlmClient)
    assert isinstance(client._cache, PgLlmCacheRepo)
    assert isinstance(client._usage, PgUsageRecorder)
    assert isinstance(client.prompts, PgPromptRepo)
    assert isinstance(client._reader, DbSettingsReader)
    # Injection points still work for tests.
    fake_client = build_llm_client(
        settings, pg, cache=InMemoryLlmCacheRepo(), usage=RecordingUsageRecorder()
    )
    assert isinstance(fake_client._cache, InMemoryLlmCacheRepo)
    assert isinstance(fake_client._usage, RecordingUsageRecorder)


async def test_create_llm_client_builds_a_fully_wired_client() -> None:
    settings = Settings(env="test", database_url=_db_url())
    client = create_llm_client(settings)
    try:
        assert isinstance(client, LiteLlmClient)
        assert client.engine is not None
        assert isinstance(client._cache, PgLlmCacheRepo)
        assert isinstance(client._usage, PgUsageRecorder)
        assert isinstance(client.prompts, PgPromptRepo)
        assert isinstance(client._reader, DbSettingsReader)
        # The settings reader is wired to the same database.
        assert (await client._runtime()).max_parallel >= 1
    finally:
        await client.aclose()


async def test_pg_repos_inside_a_client_roundtrip_through_the_db(
    pg: async_sessionmaker[AsyncSession],
) -> None:
    """End-to-end at the repo level: a client built on the Pg repos caches outputs and records
    usage readable straight from the tables."""
    settings = Settings(env="test", database_url=_db_url())
    client = build_llm_client(settings, pg)
    cache_key = "roundtrip-key"
    await client._cache.set_with_context(  # type: ignore[attr-defined]
        key=cache_key,
        task=LlmTask.CLASSIFY_TYPE,
        model="mistral/mistral-large-4",
        prompt_version="classify_type@v1",
        output={"primary_type": "method"},
        usage=_usage(),
    )
    assert await client._cache.get(cache_key) == {"primary_type": "method"}
    await client._usage.record(task=LlmTask.CLASSIFY_TYPE, usage=_usage(cached=True, cost_usd=0.0))
    async with pg.begin() as session:
        usage_rows = (await session.execute(select(LlmUsageRow))).scalars().all()
    assert len(usage_rows) == 1 and usage_rows[0].cached is True
