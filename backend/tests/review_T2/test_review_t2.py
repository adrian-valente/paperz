"""Adversarial review tests for T2 (auth/users), written by the independent reviewer.

They use the shared fixtures from ``tests/conftest.py`` (``app``, ``client``) plus ``clean_db``
from this directory. Tests that assert the *required* behaviour and currently FAIL are the
evidence for review findings; tests that PASS are regression tests.
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

from paperz.auth.secrets import hash_secret
from paperz.auth.throttle import MAX_FAILURES, login_throttle
from paperz.core.settings import Settings
from paperz.main import create_app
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


@asynccontextmanager
async def fresh_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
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
    app: FastAPI, token: str, password: str = MEMBER_PASSWORD, email: str = MEMBER_EMAIL
) -> httpx.Response:
    async with fresh_client(app) as anon:
        return await anon.post(
            "/api/v1/auth/signup",
            json={"token": token, "name": "MEMBER", "password": password},
        )


async def create_member(client: httpx.AsyncClient, app: FastAPI) -> str:
    """Admin invites MEMBER_EMAIL and the member signs up; returns the member's user id."""
    invite = await create_invite(client)
    response = await signup_with_invite(app, invite["token"])
    assert response.status_code == 200, response.text
    assert response.json()["email"] == MEMBER_EMAIL
    return cast("str", response.json()["id"])


async def admin_count(app: FastAPI) -> int:
    async with app.state.sessionmaker() as session:
        return int(
            await session.scalar(select(func.count()).select_from(User).where(User.role == "admin"))
            or 0
        )


# --- invites: hashed at rest? -----------------------------------------------------


async def test_invite_token_is_hashed_at_rest_not_plaintext(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Review finding candidate: sessions and API tokens are stored as SHA-256 digests; invite
    tokens should be too (design: hashed secrets at rest). A DB leak must not yield usable
    signup links (invites can carry role=admin)."""
    await setup_admin(client)
    invite = await create_invite(client)
    raw_token = cast("str", invite["token"])
    async with app.state.sessionmaker() as session:
        row = (await session.execute(select(Invite))).scalars().one()
    assert row.token != raw_token, "invite token is stored in PLAINTEXT in invites.token"
    assert row.token == hash_secret(raw_token), "invite token should be stored as sha256(raw)"


async def test_admin_invite_list_does_not_expose_raw_tokens(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """The raw token must be shown exactly once (POST /auth/invites response); the admin list
    should not hand out every outstanding invite secret."""
    await setup_admin(client)
    invite = await create_invite(client)
    raw_token = cast("str", invite["token"])
    response = await client.get("/api/v1/auth/invites")
    assert response.status_code == 200
    assert raw_token not in response.text, "GET /auth/invites exposes the raw invite token"


# --- concurrency: setup / signup / last-admin --------------------------------------


async def test_concurrent_setup_creates_exactly_one_admin(app: FastAPI, clean_db: None) -> None:
    """Regression: the advisory lock must serialize concurrent bootstraps."""
    async with fresh_client(app) as anon:
        responses = await asyncio.gather(
            *[
                anon.post(
                    "/api/v1/auth/setup",
                    json={
                        "name": f"User {i}",
                        "email": f"user{i}@example.org",
                        "password": "long enough password",
                    },
                )
                for i in range(5)
            ]
        )
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 403, 403, 403, 403], statuses
    assert await admin_count(app) == 1


async def test_concurrent_signup_consumes_invite_once(app: FastAPI, clean_db: None) -> None:
    """Regression: single-use invites under concurrency (FOR UPDATE + delete)."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as admin:
        await admin.post("/api/v1/auth/setup", json=ADMIN)
        invite = await create_invite(admin, email="race@example.org")
        token = cast("str", invite["token"])
        responses = await asyncio.gather(*[signup_with_invite(app, token) for _ in range(5)])
    statuses = sorted(r.status_code for r in responses)
    assert statuses == [200, 404, 404, 404, 404], statuses
    async with app.state.sessionmaker() as session:
        count = await session.scalar(
            select(func.count()).select_from(User).where(User.email == "race@example.org")
        )
    assert int(count or 0) == 1


async def test_concurrent_demotion_of_last_two_admins_cannot_leave_zero_admins(
    app: FastAPI, clean_db: None
) -> None:
    """Review finding candidate: PATCH /users/{id} checks count_admins without locking the
    user rows, so two concurrent demotions can both pass and leave ZERO admins — which makes
    GET /auth/setup-required return true again and re-opens the public bootstrap endpoint."""
    races_won = 0
    for _round in range(10):
        # fresh state per round
        async with app.state.sessionmaker() as session:
            from sqlalchemy import delete as _delete

            from paperz.models.sessions import UserSession

            await session.execute(_delete(UserSession))
            await session.execute(_delete(ApiToken))
            await session.execute(_delete(Invite))
            await session.execute(_delete(User))
            await session.commit()
        login_throttle.reset()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as admin_a:
            admin_a_body = await setup_admin(admin_a)
            member_id = await create_member(admin_a, app)
            promoted = await admin_a.patch(
                f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=csrf_headers(admin_a)
            )
            assert promoted.status_code == 200, promoted.text
            assert await admin_count(app) == 2

            headers = csrf_headers(admin_a)
            r1, r2 = await asyncio.gather(
                admin_a.patch(
                    f"/api/v1/users/{admin_a_body['id']}", json={"role": "member"}, headers=headers
                ),
                admin_a.patch(
                    f"/api/v1/users/{member_id}", json={"role": "member"}, headers=headers
                ),
            )
            remaining = await admin_count(app)
            if r1.status_code == 200 and r2.status_code == 200 and remaining == 0:
                races_won += 1
                setup = await admin_a.get("/api/v1/auth/setup-required")
                # with zero admins the public bootstrap re-opens:
                assert setup.json() == {"setup_required": True}
                async with fresh_client(app) as attacker:
                    takeover = await attacker.post(
                        "/api/v1/auth/setup",
                        json={
                            "name": "Attacker",
                            "email": "attacker@example.org",
                            "password": "attacker password",
                        },
                    )
                assert takeover.status_code == 200, "public bootstrap re-opened after the race"
                assert takeover.json()["role"] == "admin"
    assert races_won == 0, (
        f"last-admin race reproduced in {races_won}/10 rounds: both concurrent demotions "
        "returned 200 and left zero admins, re-opening POST /auth/setup publicly"
    )


async def test_setup_stays_closed_after_last_admin_demotion_attempt(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Even a single demotion attempt of the last admin must keep bootstrap closed (409)."""
    admin = await setup_admin(client)
    response = await client.patch(
        f"/api/v1/users/{admin['id']}", json={"role": "member"}, headers=csrf_headers(client)
    )
    assert response.status_code == 409
    assert (await client.get("/api/v1/auth/setup-required")).json() == {"setup_required": False}
    async with fresh_client(app) as anon:
        reopen = await anon.post(
            "/api/v1/auth/setup",
            json={
                "name": "Attacker",
                "email": "attacker@example.org",
                "password": "attacker password",
            },
        )
    assert reopen.status_code == 403


# --- cookies / sessions -------------------------------------------------------------


async def test_prod_cookies_carry_secure_flag(clean_db: None) -> None:
    """Outside dev/test the session and csrf cookies must be Secure (task T2 cookie flags)."""
    settings = Settings(
        env="prod",
        database_url=os.environ.get(
            "PAPERZ_DATABASE_URL", "postgresql+asyncpg://paperz:paperz@localhost:5432/paperz"
        ),
    )
    application = create_app(settings)
    async with application.router.lifespan_context(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/api/v1/auth/setup", json=ADMIN)
            assert response.status_code == 200, response.text
            set_cookies = response.headers.get_list("set-cookie")
            session_cookie = next(h for h in set_cookies if h.startswith("paperz_session="))
            csrf_cookie = next(h for h in set_cookies if h.startswith("csrftoken="))
            assert "Secure" in session_cookie, session_cookie
            assert "HttpOnly" in session_cookie, session_cookie
            assert "samesite=lax" in session_cookie.lower(), session_cookie
            assert "Secure" in csrf_cookie, csrf_cookie
            assert "HttpOnly" not in csrf_cookie, csrf_cookie
            assert "samesite=lax" in csrf_cookie.lower(), csrf_cookie


async def test_login_rotates_session_id_no_fixation(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Each login must issue a brand-new session id (never reuse a client-supplied value)."""
    await setup_admin(client)
    first = client.cookies.get("paperz_session")
    assert first is not None
    await client.post("/api/v1/auth/logout", headers=csrf_headers(client))
    response = await client.post(
        "/api/v1/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]}
    )
    assert response.status_code == 200
    second = client.cookies.get("paperz_session")
    assert second is not None and second != first


async def test_expired_session_is_rejected(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    raw = client.cookies.get("paperz_session")
    assert raw is not None
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == hash_secret(raw))
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_logout_clears_both_cookies(client: httpx.AsyncClient, clean_db: None) -> None:
    await setup_admin(client)
    response = await client.post("/api/v1/auth/logout", headers=csrf_headers(client))
    assert response.status_code == 204
    cleared = [
        h for h in response.headers.get_list("set-cookie") if "Max-Age=0" in h or "1970" in h
    ]
    names = {h.split("=")[0] for h in cleared}
    assert {"paperz_session", "csrftoken"} <= names, response.headers.get_list("set-cookie")


async def test_csrf_cookie_reissued_on_get_when_missing(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """A browser that lost the csrftoken cookie (it outlives the session) must be able to
    recover via a safe request, then mutate."""
    await setup_admin(client)
    client.cookies.delete("csrftoken")
    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert client.cookies.get("csrftoken") is not None
    response = await client.post(
        "/api/v1/auth/tokens", json={"name": "recovered"}, headers=csrf_headers(client)
    )
    assert response.status_code == 200, response.text


# --- CSRF coverage on every mutating session route ----------------------------------


async def test_csrf_enforced_on_every_mutating_session_route(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    member_id = await create_member(client, app)
    invite = await create_invite(client, email="second@example.org")
    token = (
        await client.post("/api/v1/auth/tokens", json={"name": "t"}, headers=csrf_headers(client))
    ).json()

    mutating_calls = [
        ("POST", "/api/v1/auth/tokens", {"name": "x"}),
        ("POST", "/api/v1/auth/invites", {"email": "x@example.org", "role": "member"}),
        ("DELETE", f"/api/v1/auth/invites/{invite['id']}", None),
        ("DELETE", f"/api/v1/auth/tokens/{token['id']}", None),
        ("PATCH", f"/api/v1/users/{member_id}", {"role": "admin"}),
        ("POST", "/api/v1/auth/logout", None),  # last: it ends the session
    ]
    for method, path, body in mutating_calls:
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, (
            f"{method} {path} without CSRF header -> {response.status_code}"
        )
        # and with the header it is not a CSRF rejection
        response = await client.request(method, path, json=body, headers=csrf_headers(client))
        assert response.status_code != 403, (
            f"{method} {path} with CSRF header -> {response.status_code}"
        )


async def test_bearer_requests_are_exempt_from_csrf_but_still_authorized(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    raw_token = (
        await client.post("/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client))
    ).json()["token"]
    async with fresh_client(app) as api_client:
        # no CSRF header at all — bearer auth must not require it
        created = await api_client.post(
            "/api/v1/auth/tokens", json={"name": "bearer"}, headers=bearer(raw_token)
        )
        assert created.status_code == 200, created.text
        deleted = await api_client.delete(
            f"/api/v1/auth/tokens/{created.json()['id']}", headers=bearer(raw_token)
        )
        assert deleted.status_code == 204
        # a wrong bearer token is 401 even when a valid session cookie is also present
        api_client.cookies.set("paperz_session", client.cookies.get("paperz_session") or "")
        bad = await api_client.get("/api/v1/auth/me", headers=bearer("pz_wrongwrongwrong"))
        assert bad.status_code == 401


# --- current role from the DB on every request --------------------------------------


async def test_role_change_applies_immediately_to_existing_sessions_and_tokens(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    member_id = await create_member(client, app)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as member:
        login = await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        assert login.status_code == 200
        # member cannot list users yet
        assert (await member.get("/api/v1/users")).status_code == 403
        member_token = (
            await member.post(
                "/api/v1/auth/tokens", json={"name": "m"}, headers=csrf_headers(member)
            )
        ).json()["token"]

        # promote -> the SAME session and token must immediately gain admin
        promoted = await client.patch(
            f"/api/v1/users/{member_id}", json={"role": "admin"}, headers=csrf_headers(client)
        )
        assert promoted.status_code == 200
        assert (await member.get("/api/v1/users")).status_code == 200
        assert (await member.get("/api/v1/users", headers=bearer(member_token))).status_code == 200

        # demote -> the SAME session and token must immediately lose admin
        demoted = await client.patch(
            f"/api/v1/users/{member_id}", json={"role": "member"}, headers=csrf_headers(client)
        )
        assert demoted.status_code == 200
        assert (await member.get("/api/v1/users")).status_code == 403
        assert (await member.get("/api/v1/users", headers=bearer(member_token))).status_code == 403


# --- throttle ------------------------------------------------------------------------


async def test_throttle_key_is_normalized_email(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Case/whitespace variants of the same email must hit the same throttle bucket."""
    await setup_admin(client)
    async with fresh_client(app) as anon:
        for i in range(MAX_FAILURES):
            variant = ADMIN["email"].upper() if i % 2 else ADMIN["email"]
            response = await anon.post(
                "/api/v1/auth/login", json={"email": variant, "password": "wrong password here"}
            )
            assert response.status_code == 401
        throttled = await anon.post(
            "/api/v1/auth/login", json={"email": ADMIN["email"], "password": ADMIN["password"]}
        )
        assert throttled.status_code == 429, "throttle can be bypassed via email casing"


async def test_throttle_429_does_not_reveal_whether_account_exists(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    """Unknown and known emails must behave identically once throttled (no enumeration)."""
    await setup_admin(client)
    async with fresh_client(app) as anon:
        for _ in range(MAX_FAILURES):
            await anon.post(
                "/api/v1/auth/login",
                json={"email": "ghost@example.org", "password": "wrong password here"},
            )
        ghost = await anon.post(
            "/api/v1/auth/login",
            json={"email": "ghost@example.org", "password": "whatever password"},
        )
        for _ in range(MAX_FAILURES):
            await anon.post(
                "/api/v1/auth/login",
                json={"email": ADMIN["email"], "password": "wrong password here"},
            )
        known = await anon.post(
            "/api/v1/auth/login",
            json={"email": ADMIN["email"], "password": ADMIN["password"]},
        )
    assert ghost.status_code == known.status_code == 429
    assert ghost.json() == known.json()


# --- token hygiene -------------------------------------------------------------------


async def test_revoked_token_stops_working_immediately(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    token = (
        await client.post("/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client))
    ).json()
    raw = token["token"]
    async with fresh_client(app) as api_client:
        assert (await api_client.get("/api/v1/auth/me", headers=bearer(raw))).status_code == 200
    deleted = await client.delete(
        f"/api/v1/auth/tokens/{token['id']}", headers=csrf_headers(client)
    )
    assert deleted.status_code == 204
    async with fresh_client(app) as api_client:
        assert (await api_client.get("/api/v1/auth/me", headers=bearer(raw))).status_code == 401


async def test_member_cannot_revoke_or_see_admin_token(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    admin_token = (
        await client.post("/api/v1/auth/tokens", json={"name": "a"}, headers=csrf_headers(client))
    ).json()
    await create_member(client, app)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as member:
        await member.post(
            "/api/v1/auth/login", json={"email": MEMBER_EMAIL, "password": MEMBER_PASSWORD}
        )
        assert (await member.get("/api/v1/auth/tokens")).json() == []
        response = await member.delete(
            f"/api/v1/auth/tokens/{admin_token['id']}", headers=csrf_headers(member)
        )
        assert response.status_code == 404
    async with fresh_client(app) as api_client:
        assert (
            await api_client.get("/api/v1/auth/me", headers=bearer(admin_token["token"]))
        ).status_code == 200


async def test_signup_with_already_registered_email_is_409(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    invite = await create_invite(client, email=ADMIN["email"])
    response = await signup_with_invite(app, cast("str", invite["token"]))
    assert response.status_code == 409


async def test_api_token_never_stored_raw_and_prefix_is_label_only(
    client: httpx.AsyncClient, app: FastAPI, clean_db: None
) -> None:
    await setup_admin(client)
    created = (
        await client.post("/api/v1/auth/tokens", json={"name": "ci"}, headers=csrf_headers(client))
    ).json()
    raw = cast("str", created["token"])
    async with app.state.sessionmaker() as session:
        row = (await session.execute(select(ApiToken))).scalars().one()
    assert raw not in row.hash
    assert row.hash.endswith(hash_secret(raw))
    # the listed prefix must not be enough to reconstruct the token
    listed = (await client.get("/api/v1/auth/tokens")).json()
    assert listed[0]["prefix"] == raw[:8]
    assert len(listed[0]["prefix"]) < len(raw)
