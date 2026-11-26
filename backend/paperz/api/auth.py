"""Auth API (design §13, §11). Owned by T2 (planning/2026-11-26-sprint.md).

Endpoints (all under ``/api/v1``, session-cookie auth unless noted; mutating session requests
carry the ``X-CSRF-Token`` header, enforced in ``paperz.auth.deps.current_user``):

- ``GET  /auth/setup-required``  public — true while no admin exists;
- ``GET  /auth/me``              public — the current user, 401 when anonymous;
- ``POST /auth/setup``           public — first account becomes admin, 403 once an admin exists;
- ``POST /auth/login``           public — 401 with an identical message for unknown email and
  wrong password; per-email throttling (429) after repeated failures;
- ``POST /auth/logout``          204, deletes the server-side session;
- ``POST /auth/signup``          public — invite token only, 404 unknown/used, 410 expired;
- ``GET/POST /auth/invites``, ``DELETE /auth/invites/{id}``   admin — invite tokens are stored
  hashed (SHA-256) at rest; the raw token is returned only by ``POST /auth/invites``, once, and
  redacted (``null``) in the list;
- ``GET /auth/invites/{token}``  public — invite info for the accept-invite page;
- ``GET/POST /auth/tokens``, ``DELETE /auth/tokens/{id}``     self (any authenticated user).
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import AdminUser, CurrentUser
from paperz.auth.passwords import hash_password, verify_password
from paperz.auth.secrets import (
    encode_api_token,
    hash_secret,
    new_api_token,
    new_invite_token,
    stored_token_prefix,
)
from paperz.auth.service import (
    ADMIN_GUARD_LOCK_KEY,
    admin_exists,
    find_user_by_email,
    normalize_email,
)
from paperz.auth.sessions import (
    SESSION_COOKIE_NAME,
    clear_auth_cookies,
    create_session,
    delete_session,
    set_auth_cookies,
)
from paperz.auth.throttle import login_throttle
from paperz.contracts.domain import UserRole
from paperz.core.db import get_session
from paperz.models.users import ApiToken, Invite, User
from paperz.schemas.auth import (
    ApiTokenCreated,
    ApiTokenMeta,
    CreateInviteRequest,
    CreateTokenRequest,
    InviteInfo,
    LoginRequest,
    SetupRequest,
    SetupRequired,
    SignupRequest,
)
from paperz.schemas.auth import (
    Invite as InviteOut,
)
from paperz.schemas.auth import (
    User as UserOut,
)

router = APIRouter(tags=["auth"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Invites expire after 7 days (task T2: "Invites expire (default 7 days) and are single-use").
INVITE_TTL = timedelta(days=7)

#: Fixed argon2id hash verified against when the email is unknown, so the response time of a
#: login attempt does not reveal whether the account exists (same 401 either way).
_DUMMY_HASH = hash_password("paperz-timing-equalization-dummy")


async def _find_invite(db: AsyncSession, token: str) -> Invite | None:
    """Look up an invite by the SHA-256 digest of the presented token.

    Invite tokens are stored hashed at rest (``invites.token`` holds ``sha256(raw)``, exactly
    64 hex chars in the existing ``String(64)`` column), so this is an indexed equality lookup
    on a digest — no raw secret is stored or compared, which makes the lookup timing-safe by
    construction (192-bit random tokens).
    """
    result = await db.execute(select(Invite).where(Invite.token == hash_secret(token)))
    return result.scalar_one_or_none()


async def _create_user(
    db: AsyncSession, *, email: str, name: str, password: str, role: UserRole
) -> User:
    user = User(
        email=normalize_email(email),
        password_hash=hash_password(password),
        name=name,
        role=role,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="a user with this email already exists"
        ) from None
    return user


@router.get("/auth/setup-required")
async def setup_required(db: SessionDep) -> SetupRequired:
    """True while no admin account exists, i.e. ``POST /auth/setup`` is still open."""
    return SetupRequired(setup_required=not await admin_exists(db))


@router.get("/auth/me")
async def me(user: CurrentUser, db: SessionDep) -> UserOut:
    """The current user; 401 when the request is anonymous."""
    db_user = await db.get(User, user.id)
    if db_user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not authenticated")
    return UserOut.model_validate(db_user)


@router.post("/auth/setup")
async def setup(
    body: SetupRequest, request: Request, response: Response, db: SessionDep
) -> UserOut:
    """Create the first account; it becomes ``admin``. 403 once an admin exists."""
    # Serialize concurrent bootstraps (and role changes) so exactly one can create the admin.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": ADMIN_GUARD_LOCK_KEY}
    )
    if await admin_exists(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="an admin account already exists"
        )
    user = await _create_user(
        db,
        email=body.email,
        name=body.name,
        password=body.password,
        role=UserRole.ADMIN,
    )
    session_id = await create_session(db, user.id)
    await db.commit()
    await db.refresh(user)
    set_auth_cookies(response, request.app.state.settings, session_id)
    return UserOut.model_validate(user)


@router.post("/auth/login")
async def login(
    body: LoginRequest, request: Request, response: Response, db: SessionDep
) -> UserOut:
    """Start a session. Unknown email and wrong password get the identical 401."""
    email = normalize_email(body.email)
    if login_throttle.is_throttled(email):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many failed login attempts; try again later",
        )
    user = await find_user_by_email(db, email)
    # Verify against a dummy hash when the user is unknown, so both cases cost the same.
    password_hash = user.password_hash if user is not None else _DUMMY_HASH
    if user is None or not verify_password(body.password, password_hash):
        login_throttle.record_failure(email)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid email or password"
        )
    session_id = await create_session(db, user.id)
    await db.commit()
    await db.refresh(user)
    set_auth_cookies(response, request.app.state.settings, session_id)
    return UserOut.model_validate(user)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(user: CurrentUser, request: Request, response: Response, db: SessionDep) -> None:
    """End the session: delete the server-side row and clear both cookies."""
    raw_session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if raw_session_id is not None:
        await delete_session(db, raw_session_id)
        await db.commit()
    clear_auth_cookies(response, request.app.state.settings)


@router.post("/auth/signup")
async def signup(
    body: SignupRequest, request: Request, response: Response, db: SessionDep
) -> UserOut:
    """Create an account from a single-use invite token; 404 unknown/used, 410 expired."""
    invite = await _find_invite(db, body.token)
    if invite is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invite not found")
    # Lock the invite row so two concurrent signups cannot both consume it.
    locked = (
        await db.execute(select(Invite).where(Invite.id == invite.id).with_for_update())
    ).scalar_one_or_none()
    if locked is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invite not found")
    if locked.expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="invite has expired")
    user = await _create_user(
        db,
        email=locked.email,
        name=body.name,
        password=body.password,
        role=locked.role,
    )
    await db.delete(locked)  # invites are single-use
    session_id = await create_session(db, user.id)
    await db.commit()
    await db.refresh(user)
    set_auth_cookies(response, request.app.state.settings, session_id)
    return UserOut.model_validate(user)


@router.get("/auth/invites")
async def list_invites(admin: AdminUser, db: SessionDep) -> list[InviteOut]:
    """All invites, with ``token`` redacted (null): invite tokens are hashed at rest and the
    raw secret is only ever returned by ``POST /auth/invites``, once."""
    rows = (await db.execute(select(Invite).order_by(Invite.created_at))).scalars().all()
    return [
        InviteOut(
            id=invite.id,
            token=None,
            email=invite.email,
            role=invite.role,
            expires_at=invite.expires_at,
            created_at=invite.created_at,
        )
        for invite in rows
    ]


@router.post("/auth/invites")
async def create_invite(body: CreateInviteRequest, admin: AdminUser, db: SessionDep) -> InviteOut:
    """Create an invite (default 7-day expiry).

    Only the SHA-256 digest of the token is stored; the raw token is returned exactly once, in
    this response, so the admin can build the ``/invite/{token}`` link.
    """
    raw_token = new_invite_token()
    invite = Invite(
        token=hash_secret(raw_token),
        email=normalize_email(body.email),
        role=body.role,
        expires_at=datetime.now(UTC) + INVITE_TTL,
    )
    db.add(invite)
    await db.commit()
    await db.refresh(invite)
    return InviteOut(
        id=invite.id,
        token=raw_token,
        email=invite.email,
        role=invite.role,
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )


@router.delete("/auth/invites/{invite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_invite(invite_id: UUID, admin: AdminUser, db: SessionDep) -> None:
    invite = await db.get(Invite, invite_id)
    if invite is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invite not found")
    await db.delete(invite)
    await db.commit()


@router.get("/auth/invites/{token}")
async def invite_info(token: str, db: SessionDep) -> InviteInfo:
    """Public invite info for the accept-invite page; 404 for unknown/used tokens."""
    invite = await _find_invite(db, token)
    if invite is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="invite not found")
    return InviteInfo(
        token=token,  # echoed from the URL path; the caller already has it
        email=invite.email,
        role=invite.role,
        expires_at=invite.expires_at,
        valid=invite.expires_at > datetime.now(UTC),
    )


@router.get("/auth/tokens")
async def list_tokens(user: CurrentUser, db: SessionDep) -> list[ApiTokenMeta]:
    """The current user's personal API tokens (metadata only — never the secrets)."""
    rows = (
        (
            await db.execute(
                select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [
        ApiTokenMeta(
            id=row.id,
            name=row.name,
            prefix=stored_token_prefix(row.hash),
            created_at=row.created_at,
            last_used_at=row.last_used_at,
        )
        for row in rows
    ]


@router.post("/auth/tokens")
async def create_token(
    body: CreateTokenRequest, user: CurrentUser, db: SessionDep
) -> ApiTokenCreated:
    """Create a personal API token. The full token is returned exactly once, here."""
    raw_token = new_api_token()
    row = ApiToken(
        user_id=user.id,
        hash=encode_api_token(raw_token),
        name=body.name,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return ApiTokenCreated(
        id=row.id,
        name=row.name,
        prefix=stored_token_prefix(row.hash),
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        token=raw_token,
    )


@router.delete("/auth/tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: UUID, user: CurrentUser, db: SessionDep) -> None:
    """Revoke one of the current user's own tokens (404 for other users' tokens)."""
    row = await db.get(ApiToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="token not found")
    await db.delete(row)
    await db.commit()
