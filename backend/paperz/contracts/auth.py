"""The authenticated caller, as seen by every route (design §13).

Producer: T2 (``paperz.auth.deps.current_user``). Consumers: every router that needs a user
(T5 files, T8b papers/queue/events, ...). Routes depend on ``paperz.auth.deps.CurrentUser`` /
``AdminUser``; tests override ``paperz.auth.deps.current_user`` via
``app.dependency_overrides``.
"""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from paperz.contracts.domain import UserRole


@dataclass(frozen=True)
class AuthenticatedUser:
    id: UUID
    email: str
    name: str
    role: UserRole
    via: Literal["session", "token"]
    """How the request authenticated: session cookie (browser) or ``Bearer`` API token."""

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN
