"""Fixtures for the auth/users regression tests: same pattern as ``tests/test_auth.py``
(truncate the auth tables around each db test, reset the in-memory login throttle)."""

from collections.abc import AsyncIterator

import pytest
from fastapi import FastAPI
from sqlalchemy import delete

from paperz.auth.throttle import login_throttle
from paperz.models.sessions import UserSession
from paperz.models.users import ApiToken, Invite, User


async def _truncate_auth_tables(app: FastAPI) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(delete(UserSession))
        await session.execute(delete(ApiToken))
        await session.execute(delete(Invite))
        await session.execute(delete(User))
        await session.commit()


@pytest.fixture
async def clean_db(app: FastAPI) -> AsyncIterator[None]:
    login_throttle.reset()
    await _truncate_auth_tables(app)
    yield
    login_throttle.reset()
    await _truncate_auth_tables(app)
