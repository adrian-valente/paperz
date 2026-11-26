"""API schemas for auth and user management (design §13, §11). This module is the API contract
for the auth pages (T9) — field names mirror ``frontend/src/lib/auth-api.ts`` exactly:
``User``, ``Invite``, ``InviteInfo``, ``ApiTokenMeta``, ``ApiTokenCreated`` and the request
bodies.

Password policy: argon2id hashing server-side, minimum ``MIN_PASSWORD_LENGTH`` (12) characters —
mirrored by the frontend (``lib/password.ts``).
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from paperz.auth.passwords import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH
from paperz.contracts.domain import UserRole

#: Emails are stored normalized (trimmed, lowercased); this pattern is the API-level check
#: (``email-validator`` is not a dependency, so a compact pattern is used instead of EmailStr).
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class User(BaseModel):
    """A ``users`` row as exposed to the frontend — never the password hash."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str
    role: UserRole
    created_at: datetime


class SetupRequired(BaseModel):
    """``GET /auth/setup-required``: true while no admin account exists yet."""

    setup_required: bool


class Invite(BaseModel):
    """An ``invites`` row. ``token`` is the secret part of the invite link ``/invite/{token}``;
    invites are stored hashed at rest, so the raw token appears **only** in the
    ``POST /auth/invites`` response (shown once) and is ``null`` in list responses."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    token: str | None = None
    email: str
    role: UserRole
    expires_at: datetime
    created_at: datetime


class InviteInfo(BaseModel):
    """Public view of an invite, used by the accept-invite page."""

    token: str
    email: str
    role: UserRole
    expires_at: datetime
    valid: bool
    """False when the invite is expired (unknown/used tokens are 404 instead)."""


class ApiTokenMeta(BaseModel):
    """An ``api_tokens`` row without the secret."""

    id: UUID
    name: str
    prefix: str
    """First characters of the raw token, for recognizing it in the list."""
    created_at: datetime
    last_used_at: datetime | None


class ApiTokenCreated(ApiTokenMeta):
    """Returned once, right after creation: the only time the full token is visible."""

    token: str


class LoginRequest(BaseModel):
    """``POST /auth/login``."""

    email: str = Field(pattern=EMAIL_PATTERN, max_length=320)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class SetupRequest(BaseModel):
    """``POST /auth/setup`` — creates the first (admin) account."""

    name: str = Field(min_length=1, max_length=255)
    email: str = Field(pattern=EMAIL_PATTERN, max_length=320)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class SignupRequest(BaseModel):
    """``POST /auth/signup`` — creates an account from an invite token."""

    token: str = Field(min_length=16, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


class CreateInviteRequest(BaseModel):
    """``POST /auth/invites`` (admin)."""

    email: str = Field(pattern=EMAIL_PATTERN, max_length=320)
    role: UserRole = UserRole.MEMBER


class CreateTokenRequest(BaseModel):
    """``POST /auth/tokens``."""

    name: str = Field(min_length=1, max_length=255)


class UpdateUserRoleRequest(BaseModel):
    """``PATCH /users/{id}`` (admin): change a user's role."""

    role: UserRole
