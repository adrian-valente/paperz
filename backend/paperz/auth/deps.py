"""FastAPI auth dependencies. Owned by T2; pre-created by the integrator so other tasks can
depend on the final names before T2 merges.

Until T2 implements ``current_user`` (session cookie or ``Bearer`` API token), every request is
rejected with 401. Tests of other tasks override it:
``app.dependency_overrides[current_user] = lambda: AuthenticatedUser(...)``.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status

from paperz.contracts.auth import AuthenticatedUser


async def current_user(request: Request) -> AuthenticatedUser:
    """The authenticated caller, or 401. Implemented by T2."""
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED, detail="authentication is not implemented yet"
    )


async def require_admin(
    user: Annotated[AuthenticatedUser, Depends(current_user)],
) -> AuthenticatedUser:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="admin only")
    return user


CurrentUser = Annotated[AuthenticatedUser, Depends(current_user)]
AdminUser = Annotated[AuthenticatedUser, Depends(require_admin)]
