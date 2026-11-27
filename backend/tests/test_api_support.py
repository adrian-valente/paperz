"""Shared fixtures for the T8b API tests (papers, queue, events).

The app is built with a temp ``blob_dir``; ``current_user`` is overridden as the T2 docs describe
(the 401 tests use the un-overridden app), and ``get_session`` is overridden with a
savepoint-wrapped session so route commits stay inside a transaction rolled back after the test
(same pattern as ``test_api_files.py``). NOTIFY events are only delivered on real commits, so the
SSE end-to-end test uses ``committed_db`` from ``test_queue_support`` instead.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import UserRole
from paperz.core.db import get_session
from paperz.core.settings import Settings
from paperz.main import create_app
from paperz.models.users import User

TEST_USER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="ada@example.com",
    name="Ada Lovelace",
    role=UserRole.ADMIN,
    via="token",
)


@pytest.fixture
async def api_app(tmp_path: Path) -> AsyncIterator[FastAPI]:
    application = create_app(Settings(env="test", blob_dir=tmp_path / "blobs"))
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def client(api_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=api_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture
def authed(api_app: FastAPI) -> Iterator[None]:
    api_app.dependency_overrides[current_user] = lambda: TEST_USER
    yield
    api_app.dependency_overrides.pop(current_user, None)


@pytest.fixture
async def db(api_app: FastAPI) -> AsyncIterator[AsyncSession]:
    """A savepoint-wrapped session the routes also use (via the ``get_session`` override),
    rolled back after the test. Also inserts the ``TEST_USER`` row, because ``papers.added_by``
    and ``queue_items.enqueued_by`` are foreign keys to ``users``."""
    engine = api_app.state.engine
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

        async def override_get_session() -> AsyncIterator[AsyncSession]:
            yield session

        api_app.dependency_overrides[get_session] = override_get_session
        try:
            session.add(
                User(
                    id=TEST_USER.id,
                    email=TEST_USER.email,
                    password_hash="not-a-real-hash",
                    name=TEST_USER.name,
                    role=TEST_USER.role,
                )
            )
            await session.flush()
            yield session
        finally:
            api_app.dependency_overrides.pop(get_session, None)
            await session.close()
            await transaction.rollback()
