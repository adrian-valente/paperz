"""API tests for T2's users router (``GET /api/v1/users``, ``PATCH /api/v1/users/{id}``).

Runs against this worktree's migrated Postgres; auth tables are truncated per test (see
``test_auth.py`` for the fixtures' rationale).
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from paperz.auth.throttle import login_throttle
from paperz.models.sessions import UserSession
from paperz.models.users import ApiToken, Invite, User

pytestmark = pytest.mark.db

ADMIN = {
    "name": "Ada Admin",
    "email": "admin@example.org",
    "password": "correct horse battery staple",
}
MEMBER_EMAIL = "member@example.org"
MEMBER_PASSWORD = "member password 123"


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


async def _admin_client(client: httpx.AsyncClient) -> httpx.AsyncClient:
    response = await client.post("/api/v1/auth/setup", json=ADMIN)
    assert response.status_code == 200, response.text
    return client


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    token = client.cookies.get("csrftoken")
    assert token is not None, "expected a csrftoken cookie after login/setup"
    return {"X-CSRF-Token": token}


async def _create_member(client: httpx.AsyncClient, app: FastAPI) -> str:
    """Admin creates an invite and the member signs up through it; returns the member's id."""
    response = await client.post(
        "/api/v1/auth/invites",
        json={"email": MEMBER_EMAIL, "role": "member"},
        headers=_csrf(client),
    )
    assert response.status_code == 200, response.text
    token = cast("str", response.json()["token"])
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        signup = await anon.post(
            "/api/v1/auth/signup",
            json={"token": token, "name": "Meg Member", "password": MEMBER_PASSWORD},
        )
    assert signup.status_code == 200, signup.text
    return cast("str", signup.json()["id"])


async def test_admin_lists_all_users(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await _admin_client(client)
    member_id = await _create_member(client, app)

    response = await client.get("/api/v1/users")
    assert response.status_code == 200
    users = {u["email"]: u for u in response.json()}
    assert set(users) == {ADMIN["email"], MEMBER_EMAIL}
    assert users[ADMIN["email"]]["role"] == "admin"
    assert users[MEMBER_EMAIL]["role"] == "member"
    assert users[MEMBER_EMAIL]["id"] == member_id
    for user in users.values():
        assert set(user) == {"id", "email", "name", "role", "created_at"}


async def test_users_list_requires_admin(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await _admin_client(client)
    member_id = await _create_member(client, app)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        assert (await anon.get("/api/v1/users")).status_code == 401

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as member:
        await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        assert (await member.get("/api/v1/users")).status_code == 403

    # sanity: the member id from signup matches a real user row
    async with app.state.sessionmaker() as session:
        assert (await session.get(User, UUID(member_id))) is not None


async def test_admin_can_promote_a_member(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await _admin_client(client)
    member_id = await _create_member(client, app)

    response = await client.patch(
        f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=_csrf(client)
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "admin"
    assert response.json()["id"] == member_id

    # The promoted member can now use admin routes.
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as member:
        await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        assert (await member.get("/api/v1/users")).status_code == 200


async def test_last_admin_cannot_be_demoted(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    setup = await client.post("/api/v1/auth/setup", json=ADMIN)
    admin_id = setup.json()["id"]
    await _create_member(client, app)

    response = await client.patch(
        f"/api/v1/users/{admin_id}", json={"role": "member"}, headers=_csrf(client)
    )
    assert response.status_code == 409
    assert "last" in response.json()["detail"]

    # Still an admin afterwards.
    users = (await client.get("/api/v1/users")).json()
    assert next(u for u in users if u["id"] == admin_id)["role"] == "admin"


async def test_demoting_one_of_two_admins_is_allowed(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    setup = await client.post("/api/v1/auth/setup", json=ADMIN)
    admin_id = setup.json()["id"]
    member_id = await _create_member(client, app)
    # Promote the member to admin, then demote them again: allowed (two admins exist).
    assert (
        await client.patch(
            f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=_csrf(client)
        )
    ).status_code == 200
    response = await client.patch(
        f"/api/v1/users/{member_id}", json={"role": "member"}, headers=_csrf(client)
    )
    assert response.status_code == 200
    assert response.json()["role"] == "member"
    # The original admin is untouched.
    users = (await client.get("/api/v1/users")).json()
    assert next(u for u in users if u["id"] == admin_id)["role"] == "admin"


async def test_concurrent_demotion_of_last_two_admins_keeps_one_admin(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Two concurrent PATCHes demoting both admins must never leave zero admins (which would
    re-open the public ``POST /auth/setup``): the admin count + update is serialized by an
    advisory lock, so at most one demotion succeeds (the other gets 409 — or 403 if the caller
    was itself demoted first, since the role is re-read from the DB per request)."""
    setup = await client.post("/api/v1/auth/setup", json=ADMIN)
    admin_id = setup.json()["id"]
    member_id = await _create_member(client, app)
    promoted = await client.patch(
        f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=_csrf(client)
    )
    assert promoted.status_code == 200
    # Exactly two admins now: the caller and member_id.

    r1, r2 = await asyncio.gather(
        client.patch(f"/api/v1/users/{admin_id}", json={"role": "member"}, headers=_csrf(client)),
        client.patch(f"/api/v1/users/{member_id}", json={"role": "member"}, headers=_csrf(client)),
    )
    assert not (r1.status_code == 200 and r2.status_code == 200), (r1.text, r2.text)

    async with app.state.sessionmaker() as session:
        admins = await session.scalar(
            select(func.count()).select_from(User).where(User.role == "admin")
        )
    assert int(admins or 0) >= 1
    # Bootstrap stays closed.
    assert (await client.get("/api/v1/auth/setup-required")).json() == {"setup_required": False}


async def test_patch_unknown_user_is_404(client: httpx.AsyncClient, clean_db: None) -> None:
    await _admin_client(client)
    response = await client.patch(
        f"/api/v1/users/{UUID('99999999-9999-4999-8999-999999999999')}",
        json={"role": "member"},
        headers=_csrf(client),
    )
    assert response.status_code == 404


async def test_patch_user_rejects_invalid_role(client: httpx.AsyncClient, clean_db: None) -> None:
    setup = await client.post("/api/v1/auth/setup", json=ADMIN)
    admin_id = setup.json()["id"]
    response = await client.patch(
        f"/api/v1/users/{admin_id}", json={"role": "superuser"}, headers=_csrf(client)
    )
    assert response.status_code == 422


async def test_patch_user_requires_csrf(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    setup = await client.post("/api/v1/auth/setup", json=ADMIN)
    admin_id = setup.json()["id"]
    member_id = await _create_member(client, app)
    response = await client.patch(f"/api/v1/users/{member_id}", json={"role": "admin"})
    assert response.status_code == 403
    assert admin_id  # setup succeeded


async def test_patch_user_requires_admin(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await _admin_client(client)
    member_id = await _create_member(client, app)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as member:
        await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        headers = _csrf(member)
        response = await member.patch(
            f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=headers
        )
        assert response.status_code == 403


async def test_user_row_keeps_password_hash_private(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await _admin_client(client)
    await _create_member(client, app)
    users = (await client.get("/api/v1/users")).json()
    assert all("password_hash" not in u and "password" not in u for u in users)
    async with app.state.sessionmaker() as session:
        row = (
            (await session.execute(select(User).where(User.email == ADMIN["email"])))
            .scalars()
            .one()
        )
    assert row.password_hash.startswith("$argon2id$")
    # Allow for clock skew between the Postgres container and the host (Colima): the row's
    # server-side created_at must be within a small window around "now".
    now = datetime.now(UTC)
    assert now - timedelta(minutes=5) <= row.created_at <= now + timedelta(seconds=30)
