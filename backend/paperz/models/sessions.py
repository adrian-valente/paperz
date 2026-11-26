"""Server-side sessions (design §13). Owned by T2; migration ``0003_T2_sessions`` creates the
table.

Only a SHA-256 hash of the session id is stored: the raw id lives exclusively in the HttpOnly
cookie, so a database leak does not yield usable sessions. Lookups compare hashes, never the raw
secret (see ``paperz.auth.secrets``).
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column

from paperz.models import Base


class UserSession(Base):
    """One server-side session: a row per login, deleted on logout (design §13)."""

    __tablename__ = "user_sessions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    """``sha256(raw_session_id)`` hex digest; the raw id is only in the cookie."""
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
