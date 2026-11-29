"""Tests for the parse-step wiring in ``paperz.pipeline.steps.build_steps`` (T20).

The real :class:`~paperz.pipeline.steps.parse.ParseStep` is registered for ``StepName.PARSE``,
and the GROBID client ``build_steps`` builds itself (full settings-based build) is registered on
the :class:`StepRegistry` so :meth:`StepRegistry.aclose` closes it; injected collaborators
(including an injected ``grobid``) are never closed. Database tests use the ``db`` mark (the
full build needs a sessionmaker over the test Postgres).
"""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
)
from paperz.contracts.parsing import GrobidClient
from paperz.contracts.pipeline import StepName
from paperz.core.settings import Settings
from paperz.parsing.client import GrobidHttpClient
from paperz.pipeline.base import NoopStep
from paperz.pipeline.steps import ParseStep, StepRegistry, build_steps

pytestmark = pytest.mark.db


@pytest.fixture
async def pg_sessionmaker(
    settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def test_build_steps_registers_the_real_parse_step(
    settings: Settings, pg_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    registry = build_steps(
        settings=settings,
        sessionmaker=pg_sessionmaker,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
        grobid=FakeGrobidClient(),
    )
    assert isinstance(registry[StepName.PARSE], ParseStep)
    assert isinstance(registry[StepName.ANALYZE], NoopStep)  # T21a replaces this later
    # injected collaborators are not owned (nothing to close)
    assert registry._grobid is None
    await registry.aclose()


async def test_full_build_builds_and_closes_the_grobid_client(
    settings: Settings, pg_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    registry = build_steps(settings=settings, sessionmaker=pg_sessionmaker)
    assert isinstance(registry[StepName.PARSE], ParseStep)
    assert not isinstance(registry[StepName.PARSE], NoopStep)
    grobid = registry._grobid
    assert isinstance(grobid, GrobidHttpClient)
    assert not grobid._client.is_closed
    await registry.aclose()
    assert grobid._client.is_closed
    await registry.aclose()  # idempotent


async def test_partial_injection_without_grobid_keeps_the_noop_placeholder(
    settings: Settings, pg_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    """When the source collaborators are injected and no ``grobid`` is given, no GROBID client is
    built (nothing to close) and ``parse`` keeps the sprint-1 NoopStep placeholder."""
    registry = build_steps(
        settings=settings,
        sessionmaker=pg_sessionmaker,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
    )
    assert isinstance(registry[StepName.PARSE], NoopStep)
    assert not isinstance(registry[StepName.PARSE], ParseStep)
    assert registry._grobid is None
    await registry.aclose()


async def test_injected_grobid_client_is_used_by_the_parse_step(
    settings: Settings, pg_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    fake: GrobidClient = FakeGrobidClient()
    registry = build_steps(
        settings=settings,
        sessionmaker=pg_sessionmaker,
        clients={SourceName.S2: FakeSourceClient(SourceName.S2)},
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
        grobid=fake,
    )
    step = registry[StepName.PARSE]
    assert isinstance(step, ParseStep)
    assert step._grobid is fake
    # the injected fake is not owned: aclose must not close it (FakeGrobidClient has no aclose)
    assert isinstance(registry, StepRegistry)
    await registry.aclose()
