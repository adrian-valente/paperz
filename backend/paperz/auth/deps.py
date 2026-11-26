"""FastAPI auth dependencies. Owned by T2 (design §13).

``current_user`` resolves the authenticated caller, or raises 401:

1. ``Authorization: Bearer <token>`` — a personal API token. Only the SHA-256 digest of the
   presented token is looked up (``api_tokens.hash``), and token-authenticated requests are
   exempt from the CSRF check (they are not cookie-based, so not CSRF-able).
2. The ``paperz_session`` cookie — a server-side session. Mutating requests (POST/PUT/PATCH/
   DELETE) must additionally pass the CSRF double-submit check (``X-CSRF-Token`` header equals
   the readable ``csrftoken`` cookie, compared constant-time).

Routes use ``CurrentUser`` / ``AdminUser``; tests override ``current_user`` via
``app.dependency_overrides``.
"""

import contextlib
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response, status
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.csrf import enforce_csrf, is_mutating
from paperz.auth.secrets import encode_api_token
from paperz.auth.sessions import (
    SESSION_COOKIE_NAME,
    ensure_csrf_cookie,
    get_session_user,
    prune_expired_sessions,
)
from paperz.contracts.auth import AuthenticatedUser
from paperz.core.db import get_session
from paperz.models.users import ApiToken, User


async def _user_for_api_token(db: AsyncSession, raw_token: str) -> User | None:
    """The owner of a raw API token, by digest lookup (the raw token is never stored)."""
    result = await db.execute(
        select(User)
        .join(ApiToken, ApiToken.user_id == User.id)
        .where(ApiToken.hash == encode_api_token(raw_token))
    )
    return result.scalar_one_or_none()


async def _touch_token_last_used(request: Request, raw_token: str) -> None:
    """Best-effort ``api_tokens.last_used_at`` update on a dedicated session.

    The request's own session (``get_session``) is rolled back unless the route commits, so the
    bookkeeping write must not piggyback on it — and must never fail the request.
    """
    with contextlib.suppress(SQLAlchemyError, OSError):
        sessionmaker = request.app.state.sessionmaker
        async with sessionmaker() as session:
            await session.execute(
                update(ApiToken)
                .where(ApiToken.hash == encode_api_token(raw_token))
                .values(last_used_at=datetime.now(UTC)),
                execution_options={"synchronize_session": False},
            )
            await session.commit()


async def current_user(
    request: Request,
    response: Response,
    db: Annotated[AsyncSession, Depends(get_session)],
) -> AuthenticatedUser:
    """The authenticated caller, or 401. See the module docstring for the auth order."""
    authorization = request.headers.get("Authorization")
    if authorization is not None:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="expected 'Authorization: Bearer <token>'",
            )
        user = await _user_for_api_token(db, token.strip())
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or revoked API token"
            )
        await _touch_token_last_used(request, token.strip())
        return AuthenticatedUser(
            id=user.id, email=user.email, name=user.name, role=user.role, via="token"
        )

    raw_session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_session_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated")
    if is_mutating(request.method):
        enforce_csrf(request)
    user = await get_session_user(db, raw_session_id)
    if user is None:
        # Unknown or expired session: reject, and best-effort prune expired rows in a dedicated
        # committed transaction (the request session rolls back, so it cannot delete them).
        with contextlib.suppress(SQLAlchemyError, OSError):
            await prune_expired_sessions(request.app.state.sessionmaker)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid or expired session"
        )
    # Re-issue the readable CSRF cookie if the browser lost it (it outlives the session cookie).
    ensure_csrf_cookie(request, response, request.app.state.settings)
    return AuthenticatedUser(
        id=user.id, email=user.email, name=user.name, role=user.role, via="session"
    )


async def require_admin(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
) -> AuthenticatedUser:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin only")
    return user


CurrentUser = Annotated[AuthenticatedUser, Depends(current_user)]
AdminUser = Annotated[AuthenticatedUser, Depends(require_admin)]
