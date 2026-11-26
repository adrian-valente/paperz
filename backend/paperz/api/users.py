"""Users API (design §11 ``/admin/…``, §13). Owned by T2 (planning/2026-11-26-sprint.md).

- ``GET   /users``        admin — list all users;
- ``PATCH /users/{id}``   admin — change a user's role (``{role}``), refusing to demote the
  last remaining admin (409).

Role changes take the same transaction-scoped advisory lock as ``POST /auth/setup``
(``ADMIN_GUARD_LOCK_KEY``) around the admin count + update, so two concurrent demotions of the
last two admins can never both pass the check and leave the instance with zero admins (which
would re-open the public bootstrap endpoint).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import AdminUser
from paperz.auth.service import ADMIN_GUARD_LOCK_KEY, count_admins
from paperz.contracts.domain import UserRole
from paperz.core.db import get_session
from paperz.models.users import User
from paperz.schemas.auth import UpdateUserRoleRequest
from paperz.schemas.auth import User as UserOut

router = APIRouter(tags=["users"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


@router.get("/users")
async def list_users(admin: AdminUser, db: SessionDep) -> list[UserOut]:
    rows = (await db.execute(select(User).order_by(User.created_at))).scalars().all()
    return [UserOut.model_validate(user) for user in rows]


@router.patch("/users/{user_id}")
async def update_user(
    user_id: UUID, body: UpdateUserRoleRequest, admin: AdminUser, db: SessionDep
) -> UserOut:
    """Change a user's role. The last admin cannot be demoted (409)."""
    # Serialize with setup and all other role changes: the admin count + role update must be
    # atomic with respect to other admin-set mutations (review finding: TOCTOU race).
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": ADMIN_GUARD_LOCK_KEY}
    )
    target = await db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="user not found")
    if (
        target.role == UserRole.ADMIN
        and body.role != UserRole.ADMIN
        and await count_admins(db) <= 1
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="cannot demote the last remaining admin",
        )
    target.role = body.role
    await db.commit()
    await db.refresh(target)
    return UserOut.model_validate(target)
