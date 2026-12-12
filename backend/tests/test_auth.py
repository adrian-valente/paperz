"""API tests for auth (design §13). All tests run against this worktree's migrated Postgres
(``@pytest.mark.db``); the auth tables are truncated around each test, and the in-memory login
throttle is reset, so tests are independent.

Covered: bootstrap admin, invite flow, expired/used invites, login/logout,
CSRF rejection, token auth, non-admin rejection on admin routes, hash-only secret storage.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, update

from paperz.auth.secrets import hash_secret
from paperz.auth.throttle import MAX_FAILURES, login_throttle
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


@asynccontextmanager
async def fresh_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client with an empty cookie jar (anonymous browser)."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def setup_admin(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.post("/api/v1/auth/setup", json=ADMIN)
    assert response.status_code == 200, response.text
    return cast("dict[str, Any]", response.json())


def csrf_headers(client: httpx.AsyncClient) -> dict[str, str]:
    token = client.cookies.get("csrftoken")
    assert token is not None, "expected a csrftoken cookie after login/setup"
    return {"X-CSRF-Token": token}


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def create_invite(
    client: httpx.AsyncClient, email: str = MEMBER_EMAIL, role: str = "member"
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/auth/invites", json={"email": email, "role": role}, headers=csrf_headers(client)
    )
    assert response.status_code == 200, response.text
    return cast("dict[str, Any]", response.json())


async def signup_with_invite(
    app: FastAPI, token: str, password: str = MEMBER_PASSWORD
) -> httpx.Response:
    async with fresh_client(app) as anon:
        return await anon.post(
            "/api/v1/auth/signup",
            json={"token": token, "name": "MEMBER", "password": password},
        )


# --- bootstrap / setup -----------------------------------------------------------


async def test_setup_required_until_first_admin(client: httpx.AsyncClient, clean_db: None) -> None:
    response = await client.get("/api/v1/auth/setup-required")
    assert response.status_code == 200
    assert response.json() == {"setup_required": True}

    await setup_admin(client)

    response = await client.get("/api/v1/auth/setup-required")
    assert response.json() == {"setup_required": False}


async def test_setup_creates_admin_and_starts_session(
    client: httpx.AsyncClient, clean_db: None
) -> None:
    body = await setup_admin(client)
    assert body["email"] == ADMIN["email"]
    assert body["role"] == "admin"
    assert "password_hash" not in body and "password" not in body
    assert set(body) == {"id", "email", "name", "role", "created_at"}

    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 200
    assert response.json()["id"] == body["id"]


async def test_second_setup_is_forbidden(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    async with fresh_client(app) as anon:
        response = await anon.post(
            "/api/v1/auth/setup",
            json={
                "name": "Second",
                "email": "second@example.org",
                "password": "long enough password",
            },
        )
    assert response.status_code == 403


async def test_setup_rejects_short_password(client: httpx.AsyncClient, clean_db: None) -> None:
    response = await client.post(
        "/api/v1/auth/setup",
        json={"name": "Ada", "email": "ada@example.org", "password": "short"},
    )
    assert response.status_code == 422


async def test_setup_rejects_invalid_email(client: httpx.AsyncClient, clean_db: None) -> None:
    response = await client.post(
        "/api/v1/auth/setup",
        json={"name": "Ada", "email": "not-an-email", "password": "long enough password"},
    )
    assert response.status_code == 422


async def test_me_is_401_when_anonymous(client: httpx.AsyncClient, clean_db: None) -> None:
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401


# --- login / logout / cookies ----------------------------------------------------


async def test_login_logout_flow_and_cookie_flags(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    # Log out, then log back in on the same client to inspect the login response cookies.
    response = await client.post("/api/v1/auth/logout", headers=csrf_headers(client))
    assert response.status_code == 204

    response = await client.post(
        "/api/v1/auth/login",
        json={"email": ADMIN["email"].upper(), "password": ADMIN["password"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["email"] == ADMIN["email"]  # normalized to lowercase

    set_cookies = response.headers.get_list("set-cookie")
    session_cookie = next(h for h in set_cookies if h.startswith("paperz_session="))
    csrf_cookie = next(h for h in set_cookies if h.startswith("csrftoken="))
    assert "HttpOnly" in session_cookie
    assert "samesite=lax" in session_cookie.lower()
    assert "secure" not in session_cookie.lower()  # the request came over plain http://
    assert "HttpOnly" not in csrf_cookie  # readable by the SPA for the double-submit header
    assert "samesite=lax" in csrf_cookie.lower()

    # The session row stores only the hash of the cookie value.
    raw_session = client.cookies.get("paperz_session")
    assert raw_session is not None
    async with app.state.sessionmaker() as session:
        row = (await session.execute(select(UserSession))).scalars().one()
    assert row.token_hash == hash_secret(raw_session)
    assert row.token_hash != raw_session
    assert row.expires_at > datetime.now(UTC)

    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 200

    response = await client.post("/api/v1/auth/logout", headers=csrf_headers(client))
    assert response.status_code == 204
    response = await client.get("/api/v1/auth/me")
    assert response.status_code == 401

    # The server-side session row is gone.
    async with app.state.sessionmaker() as session:
        assert (await session.execute(select(UserSession))).scalars().all() == []


async def test_login_unknown_email_and_wrong_password_are_identical(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    async with fresh_client(app) as anon:
        unknown = await anon.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.org", "password": "whatever password"},
        )
        wrong = await anon.post(
            "/api/v1/auth/login",
            json={"email": ADMIN["email"], "password": "wrong password here"},
        )
    assert unknown.status_code == 401
    assert wrong.status_code == 401
    assert unknown.json() == wrong.json() == {"detail": "invalid email or password"}


async def test_login_is_throttled_after_repeated_failures(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    async with fresh_client(app) as anon:
        for _ in range(MAX_FAILURES):
            response = await anon.post(
                "/api/v1/auth/login",
                json={"email": ADMIN["email"], "password": "wrong password here"},
            )
            assert response.status_code == 401
        # Even the correct password is refused while throttled.
        throttled = await anon.post(
            "/api/v1/auth/login",
            json={"email": ADMIN["email"], "password": ADMIN["password"]},
        )
        assert throttled.status_code == 429
        # A different email is not throttled.
        other = await anon.post(
            "/api/v1/auth/login",
            json={"email": "other@example.org", "password": "wrong password here"},
        )
        assert other.status_code == 401

    login_throttle.reset()
    async with fresh_client(app) as anon:
        response = await anon.post(
            "/api/v1/auth/login",
            json={"email": ADMIN["email"], "password": ADMIN["password"]},
        )
        assert response.status_code == 200


# --- CSRF ------------------------------------------------------------------------


async def test_mutating_session_request_without_csrf_header_is_rejected(
    client: httpx.AsyncClient, clean_db: None
) -> None:
    await setup_admin(client)
    response = await client.post("/api/v1/auth/logout")
    assert response.status_code == 403
    assert response.json() == {"detail": "CSRF token missing or invalid"}
    # The session is still alive.
    assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_mutating_session_request_with_wrong_csrf_header_is_rejected(
    client: httpx.AsyncClient, clean_db: None
) -> None:
    await setup_admin(client)
    response = await client.post(
        "/api/v1/auth/tokens", json={"name": "x"}, headers={"X-CSRF-Token": "forged"}
    )
    assert response.status_code == 403


async def test_mutating_session_request_without_csrf_cookie_is_rejected(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    raw_session = client.cookies.get("paperz_session")
    assert raw_session is not None
    async with fresh_client(app) as other:
        other.cookies.set("paperz_session", raw_session)
        response = await other.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "anything"})
    assert response.status_code == 403


async def test_csrf_header_is_accepted_on_mutating_requests(
    client: httpx.AsyncClient, clean_db: None
) -> None:
    await setup_admin(client)
    response = await client.post(
        "/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client)
    )
    assert response.status_code == 200
    response = await client.post("/api/v1/auth/logout", headers=csrf_headers(client))
    assert response.status_code == 204


# --- invites and signup ----------------------------------------------------------


async def test_invite_flow_create_info_signup(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)

    response = await client.get("/api/v1/auth/invites", headers=csrf_headers(client))
    assert response.status_code == 200
    assert response.json() == []

    invite = await create_invite(client)
    assert invite["email"] == MEMBER_EMAIL
    assert invite["role"] == "member"
    assert invite["token"]
    assert datetime.fromisoformat(invite["expires_at"]) > datetime.now(UTC) + timedelta(days=6)

    response = await client.get("/api/v1/auth/invites", headers=csrf_headers(client))
    assert [i["id"] for i in response.json()] == [invite["id"]]
    # The list redacts the token (invites are hashed at rest; the raw token was shown once,
    # by POST /auth/invites).
    assert response.json()[0]["token"] is None
    assert invite["token"] not in response.text

    # Public invite info (no auth needed).
    async with fresh_client(app) as anon:
        info = await anon.get(f"/api/v1/auth/invites/{invite['token']}")
    assert info.status_code == 200
    body = info.json()
    assert body == {
        "token": invite["token"],  # echoed from the URL path
        "email": MEMBER_EMAIL,
        "role": "member",
        "expires_at": invite["expires_at"],
        "valid": True,
    }

    # Sign up through the invite: the new account gets the invite's email and role.
    response = await signup_with_invite(app, invite["token"])
    assert response.status_code == 200, response.text
    user = response.json()
    assert user["email"] == MEMBER_EMAIL
    assert user["role"] == "member"

    async with fresh_client(app) as anon:
        # The invite is single-use: gone from the public info and rejected on reuse.
        assert (await anon.get(f"/api/v1/auth/invites/{invite['token']}")).status_code == 404
    reused = await signup_with_invite(app, invite["token"])
    assert reused.status_code == 404


async def test_expired_invite_is_410_and_reports_invalid(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    invite = await create_invite(client)

    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Invite)
            .where(Invite.id == invite["id"])
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    async with fresh_client(app) as anon:
        info = await anon.get(f"/api/v1/auth/invites/{invite['token']}")
    assert info.status_code == 200
    assert info.json()["valid"] is False

    response = await signup_with_invite(app, invite["token"])
    assert response.status_code == 410


async def test_unknown_invite_token_is_404(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    async with fresh_client(app) as anon:
        assert (await anon.get("/api/v1/auth/invites/no-such-token-value")).status_code == 404
    response = await signup_with_invite(app, "no-such-token-value")
    assert response.status_code == 404


async def test_invite_token_is_hashed_at_rest(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Only sha256(raw) is stored in ``invites.token``; the raw token exists solely in the
    POST /auth/invites response."""
    await setup_admin(client)
    invite = await create_invite(client)
    raw_token = cast("str", invite["token"])
    async with app.state.sessionmaker() as session:
        row = (await session.execute(select(Invite))).scalars().one()
    assert row.token == hash_secret(raw_token)
    assert row.token != raw_token


async def test_expired_session_is_rejected_and_pruned(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """An expired session is rejected (401) and its row is actually deleted — in a committed
    transaction, not the rolled-back request session."""
    await setup_admin(client)
    raw_session = client.cookies.get("paperz_session")
    assert raw_session is not None
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == hash_secret(raw_session))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()

    assert (await client.get("/api/v1/auth/me")).status_code == 401

    async with app.state.sessionmaker() as session:
        remaining = (
            (
                await session.execute(
                    select(UserSession).where(UserSession.token_hash == hash_secret(raw_session))
                )
            )
            .scalars()
            .all()
        )
    assert remaining == []


async def test_signup_rejects_short_password(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    invite = await create_invite(client)
    response = await signup_with_invite(app, invite["token"], password="short")
    assert response.status_code == 422


async def test_revoke_invite(client: httpx.AsyncClient, app: FastAPI, clean_db: None) -> None:
    await setup_admin(client)
    invite = await create_invite(client)
    response = await client.delete(
        f"/api/v1/auth/invites/{invite['id']}", headers=csrf_headers(client)
    )
    assert response.status_code == 204
    async with fresh_client(app) as anon:
        assert (await anon.get(f"/api/v1/auth/invites/{invite['token']}")).status_code == 404
    assert (await signup_with_invite(app, invite["token"])).status_code == 404
    # Revoking twice is a 404.
    response = await client.delete(
        f"/api/v1/auth/invites/{invite['id']}", headers=csrf_headers(client)
    )
    assert response.status_code == 404


async def test_member_is_rejected_on_admin_routes(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    invite = await create_invite(client)
    response = await signup_with_invite(app, invite["token"])
    assert response.status_code == 200
    member_id = response.json()["id"]

    async with fresh_client(app) as member:
        # Log in as the member to get a session.
        login = await member.post(
            "/api/v1/auth/login",
            json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD},
        )
        assert login.status_code == 200
        headers = csrf_headers(member)

        assert (await member.get("/api/v1/auth/invites")).status_code == 403
        assert (await member.get("/api/v1/users")).status_code == 403
        assert (
            await member.post(
                "/api/v1/auth/invites",
                json={"email": "x@example.org", "role": "member"},
                headers=headers,
            )
        ).status_code == 403
        assert (
            await member.delete(f"/api/v1/auth/invites/{invite['id']}", headers=headers)
        ).status_code == 403
        assert (
            await member.patch(
                f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=headers
            )
        ).status_code == 403


# --- API tokens ------------------------------------------------------------------


async def test_token_crud_and_bearer_auth(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)

    created = await client.post(
        "/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client)
    )
    assert created.status_code == 200
    token_body = created.json()
    raw_token = token_body["token"]
    assert raw_token.startswith("pz_")
    assert token_body["prefix"] == raw_token[:8]
    assert token_body["last_used_at"] is None

    listed = await client.get("/api/v1/auth/tokens")
    assert listed.status_code == 200
    items = listed.json()
    assert len(items) == 1
    assert items[0]["prefix"] == raw_token[:8]
    assert items[0]["name"] == "ci"
    assert "token" not in items[0]  # the secret is never listed

    # Bearer auth works, and is exempt from CSRF on mutating requests.
    async with fresh_client(app) as api_client:
        me = await api_client.get("/api/v1/auth/me", headers=bearer(raw_token))
        assert me.status_code == 200
        assert me.json()["email"] == ADMIN["email"]
        created2 = await api_client.post(
            "/api/v1/auth/tokens", json={"name": "second"}, headers=bearer(raw_token)
        )
        assert created2.status_code == 200

    # last_used_at was updated by the bearer calls.
    listed = await client.get("/api/v1/auth/tokens")
    assert listed.json()[0]["last_used_at"] is not None

    token_id = token_body["id"]
    deleted = await client.delete(f"/api/v1/auth/tokens/{token_id}", headers=csrf_headers(client))
    assert deleted.status_code == 204

    async with fresh_client(app) as api_client:
        assert (
            await api_client.get("/api/v1/auth/me", headers=bearer(raw_token))
        ).status_code == 401
    # Only the token created via bearer remains in the list.
    remaining = (await client.get("/api/v1/auth/tokens")).json()
    assert [t["name"] for t in remaining] == ["second"]

    # A malformed Authorization header is a 401, not a fallback to cookies.
    async with fresh_client(app) as api_client:
        assert (
            await api_client.get("/api/v1/auth/me", headers={"Authorization": raw_token})
        ).status_code == 401


async def test_tokens_are_scoped_to_their_owner(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    invite = await create_invite(client)
    await signup_with_invite(app, invite["token"])

    admin_token = (
        await client.post(
            "/api/v1/auth/tokens", json={"name": "admin"}, headers=csrf_headers(client)
        )
    ).json()

    async with fresh_client(app) as member:
        await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        headers = csrf_headers(member)
        # The member cannot see or revoke the admin's token.
        assert (await member.get("/api/v1/auth/tokens")).json() == []
        response = await member.delete(f"/api/v1/auth/tokens/{admin_token['id']}", headers=headers)
        assert response.status_code == 404

    # The admin's token still works.
    async with fresh_client(app) as api_client:
        assert (
            await api_client.get("/api/v1/auth/me", headers=bearer(admin_token["token"]))
        ).status_code == 200


async def test_token_hash_stored_not_raw(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    created = await client.post(
        "/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client)
    )
    raw_token = created.json()["token"]
    async with app.state.sessionmaker() as session:
        row = (await session.execute(select(ApiToken))).scalars().one()
    assert raw_token not in row.hash
    assert row.hash.endswith(hash_secret(raw_token))
    # The listed prefix is only a label: not enough to reconstruct the token.
    listed = (await client.get("/api/v1/auth/tokens")).json()
    assert listed[0]["prefix"] == raw_token[:8]
    assert len(listed[0]["prefix"]) < len(raw_token)
