"""Server-side sessions and their cookies (design §13).

Cookie contract (mirrors ``frontend/src/lib/csrf.ts``):

- ``paperz_session`` — HttpOnly, SameSite=Lax, ``Secure`` exactly when the request reached the
  API over HTTPS (design §13); carries the raw session id. Only its SHA-256 digest is stored in
  ``user_sessions.token_hash``.
- ``csrftoken`` — readable (NOT HttpOnly) so the SPA can echo it in the ``X-CSRF-Token`` header
  on mutating requests (double-submit cookie, see ``paperz.auth.csrf``). Long-lived so it
  outlives the session cookie and a logged-in browser never gets locked out.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import Request, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.auth.secrets import hash_secret, new_secret, new_session_id
from paperz.models.sessions import UserSession
from paperz.models.users import User

SESSION_COOKIE_NAME = "paperz_session"
CSRF_COOKIE_NAME = "csrftoken"
CSRF_HEADER_NAME = "X-CSRF-Token"

#: Session lifetime; matches the session cookie's Max-Age.
SESSION_TTL = timedelta(days=30)
#: CSRF cookie lifetime (Django-style: long-lived, refreshed whenever it is missing).
CSRF_COOKIE_TTL = timedelta(days=365)


def cookie_secure(request: Request) -> bool:
    """``Secure`` attribute exactly when the request reached paperz over HTTPS (design §13).

    Behind the reverse proxy the API sees plain HTTP and trusts ``X-Forwarded-Proto``
    (uvicorn runs with ``--forwarded-allow-ips``), so ``request.url.scheme`` is the scheme the
    browser used. ``PAPERZ_ENV`` deliberately plays no role here.
    """
    return request.url.scheme == "https"


def set_auth_cookies(request: Request, response: Response, session_id: str) -> None:
    """Set the session and CSRF cookies after login/setup/signup."""
    secure = cookie_secure(request)
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_id,
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        CSRF_COOKIE_NAME,
        new_secret(32),
        max_age=int(CSRF_COOKIE_TTL.total_seconds()),
        path="/",
        secure=secure,
        httponly=False,
        samesite="lax",
    )


def ensure_csrf_cookie(request: Request, response: Response) -> None:
    """Issue a fresh ``csrftoken`` cookie when the request did not carry one (e.g. the browser
    kept the session cookie but lost the CSRF cookie)."""
    if request.cookies.get(CSRF_COOKIE_NAME) is None:
        response.set_cookie(
            CSRF_COOKIE_NAME,
            new_secret(32),
            max_age=int(CSRF_COOKIE_TTL.total_seconds()),
            path="/",
            secure=cookie_secure(request),
            httponly=False,
            samesite="lax",
        )


def clear_auth_cookies(request: Request, response: Response) -> None:
    """Clear both cookies on logout."""
    secure = cookie_secure(request)
    response.delete_cookie(
        SESSION_COOKIE_NAME, path="/", secure=secure, httponly=True, samesite="lax"
    )
    response.delete_cookie(CSRF_COOKIE_NAME, path="/", secure=secure, samesite="lax")


async def create_session(db: AsyncSession, user_id: UUID) -> str:
    """Create a ``user_sessions`` row for ``user_id``; returns the raw session id (cookie value).

    The row is flushed, not committed — the caller commits together with its other changes.
    """
    raw = new_session_id()
    db.add(
        UserSession(
            user_id=user_id,
            token_hash=hash_secret(raw),
            expires_at=datetime.now(UTC) + SESSION_TTL,
        )
    )
    await db.flush()
    return raw


async def get_session_user(db: AsyncSession, raw_session_id: str) -> User | None:
    """The user behind a raw session id, or ``None`` when unknown/expired.

    Lookup is by SHA-256 digest, so no raw secret is ever compared or stored. Expired rows are
    only *rejected* here; their deletion happens in ``prune_expired_sessions``, in its own
    committed transaction (the request session is rolled back unless the route commits, so a
    delete issued here would be lost).
    """
    result = await db.execute(
        select(UserSession).where(UserSession.token_hash == hash_secret(raw_session_id))
    )
    session_row = result.scalar_one_or_none()
    if session_row is None:
        return None
    if session_row.expires_at <= datetime.now(UTC):
        return None
    return await db.get(User, session_row.user_id)


async def prune_expired_sessions(sessionmaker: async_sessionmaker[AsyncSession]) -> int:
    """Delete all expired ``user_sessions`` rows in a dedicated, committed transaction.

    Returns the number of rows removed. Best-effort hygiene: callers should not fail the
    request if this errors.
    """
    async with sessionmaker() as session:
        result = await session.execute(
            delete(UserSession)
            .where(UserSession.expires_at <= datetime.now(UTC))
            .returning(UserSession.id)
        )
        removed = len(result.all())
        await session.commit()
    return removed


async def delete_session(db: AsyncSession, raw_session_id: str) -> None:
    """Delete the session row for a raw session id (logout)."""
    await db.execute(
        delete(UserSession).where(UserSession.token_hash == hash_secret(raw_session_id))
    )
    await db.flush()
