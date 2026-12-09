"""Shared fixtures.

Database tests are marked ``@pytest.mark.db`` and need ``PAPERZ_DATABASE_URL`` pointing at a
migrated database (``make test`` starts one per worktree). Each test runs inside a transaction
that is rolled back, so tests never see each other's data.

Tests marked ``@pytest.mark.private_fixtures`` need ``tests/fixtures_private/`` (recordings and
full texts that cannot be redistributed; see its README). The public repository is exported
without that directory, so there they are skipped.
"""

import os
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.core.settings import Settings
from paperz.main import create_app
from tests.fixture_support import PRIVATE_FIXTURES_DIR


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    skip_db = None
    if not os.environ.get("PAPERZ_DATABASE_URL"):
        skip_db = pytest.mark.skip(reason="PAPERZ_DATABASE_URL not set (run `make test`)")
    skip_private = None
    if not PRIVATE_FIXTURES_DIR.is_dir():
        skip_private = pytest.mark.skip(reason="tests/fixtures_private/ is not in this repository")
    for item in items:
        if skip_db is not None and "db" in item.keywords:
            item.add_marker(skip_db)
        if skip_private is not None and "private_fixtures" in item.keywords:
            item.add_marker(skip_private)


@pytest.fixture
def settings() -> Settings:
    return Settings(env="test")


@pytest.fixture
async def db_session(settings: Settings) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(bind=connection, join_transaction_mode="create_savepoint")
        try:
            yield session
        finally:
            await session.close()
            await transaction.rollback()
    await engine.dispose()


@pytest.fixture
async def app(settings: Settings) -> AsyncIterator[FastAPI]:
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
