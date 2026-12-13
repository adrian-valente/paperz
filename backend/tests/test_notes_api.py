"""The "Human notes" API on the paper page — design §4.6 ``user_paper_state.note_md``, private
per user.

Covers: anonymous 401; 404 for an unknown paper (GET and PUT); GET with no row; PUT create /
update / whitespace-clears-to-null; exactly-at and above the 100 000 character limit (422);
two users' notes independent (each GET sees only their own, both rows exist); ``starred`` /
``read_status`` preserved on update and defaulted on insert; ``updated_at`` refreshed on save.

Same fixtures as ``test_annotations_api.py`` (``test_api_support``): the app with
``current_user`` overridden per test and ``get_session`` overridden with a savepoint-wrapped
session, so route commits stay inside a rolled-back transaction.
"""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import PaperStatus, UserRole
from paperz.models.enums import ReadStatus
from paperz.models.papers import Paper
from paperz.models.users import User, UserPaperState
from paperz.schemas.papers import MAX_NOTE_MD_CHARS
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

OTHER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="other@example.com",
    name="Otto Other",
    role=UserRole.MEMBER,
    via="token",
)


@pytest.fixture
async def users(db: AsyncSession) -> dict[str, AuthenticatedUser]:
    """Insert the second member (TEST_USER, the admin, is inserted by the ``db`` fixture)."""
    db.add(
        User(
            id=OTHER.id,
            email=OTHER.email,
            password_hash="not-a-real-hash",
            name=OTHER.name,
            role=OTHER.role,
        )
    )
    await db.flush()
    return {"admin": TEST_USER, "other": OTHER}


@pytest.fixture
def as_user(api_app: FastAPI) -> Iterator[Callable[[AuthenticatedUser], None]]:
    """Override ``current_user`` with the given caller for the duration of the test."""

    def _set(user: AuthenticatedUser) -> None:
        api_app.dependency_overrides[current_user] = lambda: user

    yield _set
    api_app.dependency_overrides.pop(current_user, None)


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    kwargs.setdefault("in_library", True)  # notes are a library-paper write (L2 guard)
    paper = Paper(title="A Paper", status=PaperStatus.READY, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


def _path(paper_id: UUID) -> str:
    return f"/api/v1/papers/{paper_id}/notes"


async def _row(db: AsyncSession, user_id: UUID, paper_id: UUID) -> UserPaperState | None:
    return await db.get(UserPaperState, (user_id, paper_id))


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_notes_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(_path(UNKNOWN))).status_code == 401
    assert (await client.put(_path(UNKNOWN), json={"note_md": "x"})).status_code == 401


# --------------------------------------------------------------------------- GET /papers/{id}/notes
# ---------------------------------------------------------------------------


async def test_get_unknown_paper_404(
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    as_user(users["admin"])
    response = await client.get(_path(UNKNOWN))
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_get_without_row_returns_nulls(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["admin"])
    response = await client.get(_path(paper.id))
    assert response.status_code == 200
    assert response.json() == {"note_md": None, "updated_at": None}


# --------------------------------------------------------------------------- PUT /papers/{id}/notes
# ---------------------------------------------------------------------------


async def test_put_unknown_paper_404(
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    as_user(users["admin"])
    response = await client.put(_path(UNKNOWN), json={"note_md": "hello"})
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_put_creates_row_with_defaults_and_returns_note(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["admin"])
    response = await client.put(_path(paper.id), json={"note_md": "# My note\n\nRead §3."})
    assert response.status_code == 200
    body = response.json()
    assert body["note_md"] == "# My note\n\nRead §3."
    assert body["updated_at"] is not None
    # The row was created with the other user_paper_state fields at their defaults.
    row = await _row(db, TEST_USER.id, paper.id)
    assert row is not None
    assert row.note_md == "# My note\n\nRead §3."
    assert row.starred is False
    assert row.read_status == ReadStatus.UNREAD
    # GET now returns the saved note.
    got = await client.get(_path(paper.id))
    assert got.json()["note_md"] == "# My note\n\nRead §3."
    assert got.json()["updated_at"] == body["updated_at"]


async def test_put_updates_existing_note_and_refreshes_updated_at(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    row = UserPaperState(
        user_id=TEST_USER.id,
        paper_id=paper.id,
        note_md="old",
        updated_at=datetime(2020, 1, 1, tzinfo=UTC),
    )
    db.add(row)
    await db.flush()
    as_user(users["admin"])
    response = await client.put(_path(paper.id), json={"note_md": "new"})
    assert response.status_code == 200
    assert response.json()["note_md"] == "new"
    assert datetime.fromisoformat(response.json()["updated_at"]) > datetime(2020, 1, 1, tzinfo=UTC)
    await db.refresh(row)
    assert row.note_md == "new"


async def test_put_whitespace_only_clears_note(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    db.add(UserPaperState(user_id=TEST_USER.id, paper_id=paper.id, note_md="keep me"))
    await db.flush()
    as_user(users["admin"])
    response = await client.put(_path(paper.id), json={"note_md": "   \n\t  "})
    assert response.status_code == 200
    assert response.json()["note_md"] is None
    assert response.json()["updated_at"] is not None
    row = await _row(db, TEST_USER.id, paper.id)
    assert row is not None
    assert row.note_md is None
    # GET agrees.
    got = await client.get(_path(paper.id))
    assert got.json()["note_md"] is None


async def test_put_at_limit_ok_above_limit_422(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["admin"])
    at_limit = await client.put(_path(paper.id), json={"note_md": "x" * MAX_NOTE_MD_CHARS})
    assert at_limit.status_code == 200
    assert at_limit.json()["note_md"] == "x" * MAX_NOTE_MD_CHARS
    above = await client.put(_path(paper.id), json={"note_md": "x" * (MAX_NOTE_MD_CHARS + 1)})
    assert above.status_code == 422
    # The failed save did not touch the stored note.
    row = await _row(db, TEST_USER.id, paper.id)
    assert row is not None
    assert row.note_md == "x" * MAX_NOTE_MD_CHARS


async def test_put_missing_body_field_422(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["admin"])
    response = await client.put(_path(paper.id), json={})
    assert response.status_code == 422


async def test_two_users_notes_are_independent(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    # The admin saves a note; the other user has none yet.
    as_user(users["admin"])
    assert (await client.put(_path(paper.id), json={"note_md": "admin's note"})).status_code == 200
    as_user(users["other"])
    got = await client.get(_path(paper.id))
    assert got.json() == {"note_md": None, "updated_at": None}
    # The other user saves their own; the admin's is untouched and never returned to them.
    assert (await client.put(_path(paper.id), json={"note_md": "otto's note"})).status_code == 200
    as_user(users["admin"])
    got = await client.get(_path(paper.id))
    assert got.json()["note_md"] == "admin's note"
    as_user(users["other"])
    got = await client.get(_path(paper.id))
    assert got.json()["note_md"] == "otto's note"
    # Both rows exist, one per user.
    rows = (
        (
            await db.execute(
                select(UserPaperState)
                .where(UserPaperState.paper_id == paper.id)
                .order_by(UserPaperState.user_id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2
    assert {row.user_id for row in rows} == {TEST_USER.id, OTHER.id}
    assert {row.note_md for row in rows} == {"admin's note", "otto's note"}


async def test_put_preserves_starred_and_read_status(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    db.add(
        UserPaperState(
            user_id=TEST_USER.id,
            paper_id=paper.id,
            starred=True,
            read_status=ReadStatus.READ,
            note_md=None,
        )
    )
    await db.flush()
    as_user(users["admin"])
    response = await client.put(_path(paper.id), json={"note_md": "note"})
    assert response.status_code == 200
    row = await _row(db, TEST_USER.id, paper.id)
    assert row is not None
    assert row.note_md == "note"
    assert row.starred is True
    assert row.read_status == ReadStatus.READ
