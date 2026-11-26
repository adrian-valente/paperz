"""Account-level helpers shared by the auth and users routers (T2)."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import UserRole
from paperz.models.users import User

#: Key of the transaction-scoped Postgres advisory lock that serializes every mutation of the
#: admin set — ``POST /auth/setup`` (bootstrap) and ``PATCH /users/{id}`` (role changes). Both
#: must hold this lock while they count admins and write, so two concurrent demotions of the
#: last two admins can never both pass the "at least one admin remains" check (which would
#: leave zero admins and re-open the public bootstrap endpoint).
ADMIN_GUARD_LOCK_KEY = "paperz:auth:admin-guard"


def normalize_email(email: str) -> str:
    """Canonical form of an email address: trimmed and lowercased (the ``users.email`` unique
    constraint is applied to this form)."""
    return email.strip().lower()


async def find_user_by_email(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(User.email == normalize_email(email)))
    return result.scalar_one_or_none()


async def admin_exists(db: AsyncSession) -> bool:
    """True when at least one ``admin`` user exists (gates ``POST /auth/setup``)."""
    return (
        await db.scalar(select(User.id).where(User.role == UserRole.ADMIN).limit(1))
    ) is not None


async def count_admins(db: AsyncSession) -> int:
    return int(
        await db.scalar(select(func.count()).select_from(User).where(User.role == UserRole.ADMIN))
        or 0
    )
