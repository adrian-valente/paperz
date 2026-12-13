"""The annotations API — every route and permission (anonymous 401, author,
other member, admin), validation (foreign/non-PDF/unstored artifact, page 0 and beyond the known
page count, too many rects, inverted rect, long quote/note), null-clears-note, ordering, grouping
by current vs replaced PDF, ``PaperDetail.reader`` / ``annotation_count``, and an upload moving
the paper's annotations to ``other_pdfs``.

Same fixtures as ``test_api_papers.py`` / ``test_api_search_annotations_contract.py``
(``test_api_support``): the app with ``current_user`` overridden per test and ``get_session``
overridden with a savepoint-wrapped session, so route commits stay inside a rolled-back
transaction. Event *payloads* are tested in ``test_annotations_events.py`` (NOTIFY needs a real
commit).
"""

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.annotations import MAX_QUOTE_CHARS, MAX_RECTS, AnnotationColor
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName, UserRole
from paperz.models.analysis import Chunk
from paperz.models.annotations import Annotation
from paperz.models.papers import Artifact, Paper
from paperz.models.users import User
from paperz.schemas.annotations import PaperAnnotationsResponse
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

AUTHOR = AuthenticatedUser(
    id=uuid.uuid4(),
    email="author@example.com",
    name="Ann Author",
    role=UserRole.MEMBER,
    via="token",
)
OTHER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="other@example.com",
    name="Otto Other",
    role=UserRole.MEMBER,
    via="token",
)

PDF_BYTES = (
    b"%PDF-1.4\n"
    + b"% a plausible test pdf payload, padded past the 10 KB minimum\n"
    + b"x" * 11_000
)

RECT = {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}


@pytest.fixture
async def users(db: AsyncSession) -> dict[str, AuthenticatedUser]:
    """Insert the two member users (TEST_USER, the admin, is inserted by the ``db`` fixture)."""
    for user in (AUTHOR, OTHER):
        db.add(
            User(
                id=user.id,
                email=user.email,
                password_hash="not-a-real-hash",
                name=user.name,
                role=user.role,
            )
        )
    await db.flush()
    return {"admin": TEST_USER, "author": AUTHOR, "other": OTHER}


@pytest.fixture
def as_user(api_app: FastAPI) -> Iterator[Callable[[AuthenticatedUser], None]]:
    """Override ``current_user`` with the given caller for the duration of the test."""

    def _set(user: AuthenticatedUser) -> None:
        api_app.dependency_overrides[current_user] = lambda: user

    yield _set
    api_app.dependency_overrides.pop(current_user, None)


# --------------------------------------------------------------------------- helpers
# ---------------------------------------------------------------------------


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    kwargs.setdefault("in_library", True)  # annotations are a library-paper write (L2 guard)
    paper = Paper(title="A Paper", status=PaperStatus.READY, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def _pdf(
    db: AsyncSession,
    paper_id: UUID,
    *,
    source: SourceName = SourceName.UPLOAD,
    created_at: datetime | None = None,
) -> Artifact:
    artifact = Artifact(
        paper_id=paper_id,
        kind=ArtifactKind.PDF,
        storage_key=f"pdf/{uuid.uuid4().hex}",
        mime="application/pdf",
        source=source,
        created_at=created_at,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def _non_pdf_artifact(db: AsyncSession, paper_id: UUID) -> Artifact:
    artifact = Artifact(
        paper_id=paper_id,
        kind=ArtifactKind.CODE,
        url="https://example.com/code",
        storage_key=f"code/{uuid.uuid4().hex}",
        source=SourceName.REGEX_EXTRACTED,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def _annotation(
    db: AsyncSession,
    paper_id: UUID,
    artifact_id: UUID,
    user_id: UUID,
    *,
    page: int = 1,
    y0: float = 0.2,
    created_at: datetime | None = None,
) -> Annotation:
    stamp = created_at or datetime(2026, 1, 1, tzinfo=UTC)
    row = Annotation(
        id=uuid.uuid4(),
        paper_id=paper_id,
        artifact_id=artifact_id,
        user_id=user_id,
        page=page,
        rects=[{"x0": 0.1, "y0": y0, "x1": 0.9, "y1": y0 + 0.05}],
        quote=f"quote at page {page} y {y0}",
        note_md=None,
        color=AnnotationColor.YELLOW,
        created_at=stamp,
        updated_at=stamp,
    )
    db.add(row)
    await db.flush()
    return row


def _body(artifact_id: UUID, **overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "artifact_id": str(artifact_id),
        "page": 2,
        "rects": [RECT],
        "quote": "multi-head attention",
    }
    body.update(overrides)
    return body


def _list_path(paper_id: UUID) -> str:
    return f"/api/v1/papers/{paper_id}/annotations"


def _path(annotation_id: UUID) -> str:
    return f"/api/v1/annotations/{annotation_id}"


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_annotation_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(_list_path(UNKNOWN))).status_code == 401
    assert (await client.post(_list_path(UNKNOWN), json=_body(UNKNOWN))).status_code == 401
    assert (await client.patch(_path(UNKNOWN), json={"note_md": "x"})).status_code == 401
    assert (await client.delete(_path(UNKNOWN))).status_code == 401


# ---------------------------------------------------------- GET /papers/{id}/annotations
# ---------------------------------------------------------------------------


async def test_list_unknown_paper_404(
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    as_user(users["author"])
    response = await client.get(_list_path(UNKNOWN))
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_list_groups_and_current_artifact_id(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["author"])
    # No PDF at all: current_artifact_id is None, both groups empty.
    response = await client.get(_list_path(paper.id))
    assert response.status_code == 200
    assert response.json() == {
        "current_artifact_id": None,
        "current": [],
        "other_pdfs": [],
    }
    # A PDF without annotations: current_artifact_id is set, groups still empty.
    current = await _pdf(db, paper.id)
    response = await client.get(_list_path(paper.id))
    assert response.json()["current_artifact_id"] == str(current.id)
    assert response.json()["current"] == []
    assert response.json()["other_pdfs"] == []


async def test_list_groups_current_vs_other_pdfs_and_orders(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    old_pdf = await _pdf(db, paper.id, created_at=datetime(2020, 1, 1, tzinfo=UTC))
    current_pdf = await _pdf(db, paper.id)  # newest non-preprint upload -> current
    author = users["author"]
    # The current group is sorted by page, then the first rect's y0, then created_at.
    a_page2 = await _annotation(db, paper.id, current_pdf.id, author.id, page=2, y0=0.1)
    a_page1_high = await _annotation(db, paper.id, current_pdf.id, author.id, page=1, y0=0.8)
    a_page1_low = await _annotation(db, paper.id, current_pdf.id, author.id, page=1, y0=0.2)
    # created_at breaks the y0 tie: older first.
    t1 = datetime(2026, 2, 1, tzinfo=UTC)
    t2 = datetime(2026, 3, 1, tzinfo=UTC)
    a_tie_newer = await _annotation(
        db, paper.id, current_pdf.id, author.id, page=3, y0=0.5, created_at=t2
    )
    a_tie_older = await _annotation(
        db, paper.id, current_pdf.id, author.id, page=3, y0=0.5, created_at=t1
    )
    other = await _annotation(db, paper.id, old_pdf.id, author.id, page=9, y0=0.9)

    as_user(users["other"])  # any signed-in user reads them all
    response = await client.get(_list_path(paper.id))
    assert response.status_code == 200
    payload = PaperAnnotationsResponse.model_validate(response.json())
    assert payload.current_artifact_id == current_pdf.id
    assert [a.id for a in payload.current] == [
        a_page1_low.id,
        a_page1_high.id,
        a_page2.id,
        a_tie_older.id,
        a_tie_newer.id,
    ]
    assert [a.id for a in payload.other_pdfs] == [other.id]
    # The other PDF's annotation carries its quote + page (listed, not drawn).
    assert payload.other_pdfs[0].artifact_id == old_pdf.id
    assert payload.other_pdfs[0].page == 9
    assert payload.other_pdfs[0].quote.startswith("quote at page 9")


async def test_can_edit_can_delete_reflect_the_caller(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    annotation = await _annotation(db, paper.id, pdf.id, users["author"].id)

    as_user(users["author"])
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current[0].can_edit is True
    assert payload.current[0].can_delete is True

    as_user(users["other"])
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current[0].can_edit is False
    assert payload.current[0].can_delete is False

    as_user(users["admin"])  # admin may delete but not edit others' annotations
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current[0].can_edit is False
    assert payload.current[0].can_delete is True
    assert payload.current[0].author.id == users["author"].id
    assert payload.current[0].author.name == users["author"].name
    assert payload.current[0].id == annotation.id


# --------------------------------------------------------- POST /papers/{id}/annotations
# ---------------------------------------------------------------------------


async def test_create_roundtrip_defaults_and_201(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    as_user(users["author"])
    response = await client.post(
        _list_path(paper.id),
        json=_body(pdf.id, note_md="key point", color="blue"),
    )
    assert response.status_code == 201
    created = response.json()
    assert created["paper_id"] == str(paper.id)
    assert created["artifact_id"] == str(pdf.id)
    assert created["page"] == 2
    assert created["rects"] == [RECT]
    assert created["quote"] == "multi-head attention"
    assert created["note_md"] == "key point"
    assert created["color"] == "blue"
    assert created["author"] == {"id": str(users["author"].id), "name": users["author"].name}
    assert created["can_edit"] is True and created["can_delete"] is True
    # Default color is yellow when omitted.
    response = await client.post(_list_path(paper.id), json=_body(pdf.id, page=3))
    assert response.status_code == 201
    assert response.json()["color"] == AnnotationColor.YELLOW.value
    assert response.json()["note_md"] is None
    # And it shows up in the current group of the list.
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert len(payload.current) == 2
    assert payload.current_artifact_id == pdf.id


async def test_create_on_a_replaced_pdf_is_allowed_but_lands_in_other_pdfs(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    old_pdf = await _pdf(db, paper.id, created_at=datetime(2020, 1, 1, tzinfo=UTC))
    current_pdf = await _pdf(db, paper.id)
    as_user(users["author"])
    response = await client.post(_list_path(paper.id), json=_body(old_pdf.id, page=4))
    assert response.status_code == 201
    assert response.json()["artifact_id"] == str(old_pdf.id)
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current_artifact_id == current_pdf.id
    assert payload.current == []
    assert [a.artifact_id for a in payload.other_pdfs] == [old_pdf.id]


async def test_create_validation(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    other_paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    foreign_pdf = await _pdf(db, other_paper.id)
    code = await _non_pdf_artifact(db, paper.id)
    unstored_pdf = await _pdf(db, paper.id)  # kind=pdf but no blob bytes
    unstored_pdf.storage_key = None
    await db.flush()
    as_user(users["author"])

    # Unknown paper.
    assert (await client.post(_list_path(UNKNOWN), json=_body(pdf.id))).status_code == 404
    # artifact_id must be a stored PDF of *this* paper.
    for bad in (foreign_pdf.id, code.id, unstored_pdf.id, UNKNOWN):
        response = await client.post(_list_path(paper.id), json=_body(bad))
        assert response.status_code == 422, bad
        assert "stored PDF of this paper" in response.json()["detail"]
    # Schema-level validation (422 from the request contract).
    assert (await client.post(_list_path(paper.id), json=_body(pdf.id, page=0))).status_code == 422
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, rects=[]))
    ).status_code == 422
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, rects=[RECT] * (MAX_RECTS + 1)))
    ).status_code == 422
    inverted = {"x0": 0.9, "y0": 0.2, "x1": 0.1, "y1": 0.25}  # x0 > x1
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, rects=[inverted]))
    ).status_code == 422
    degenerate = {"x0": 0.5, "y0": 0.2, "x1": 0.5, "y1": 0.3}  # x0 == x1
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, rects=[degenerate]))
    ).status_code == 422
    out_of_unit = {"x0": -0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, rects=[out_of_unit]))
    ).status_code == 422
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, quote=""))
    ).status_code == 422
    assert (
        await client.post(
            _list_path(paper.id), json=_body(pdf.id, quote="x" * (MAX_QUOTE_CHARS + 1))
        )
    ).status_code == 422
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, note_md="x" * 10_001))
    ).status_code == 422
    assert (
        await client.post(_list_path(paper.id), json=_body(pdf.id, color="orange"))
    ).status_code == 422


async def test_create_page_beyond_known_page_count_422(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    # The parse wrote chunks up to page 5: the page count is known.
    db.add(Chunk(paper_id=paper.id, ordinal=0, text="passage", page_from=1, page_to=5))
    await db.flush()
    as_user(users["author"])
    response = await client.post(_list_path(paper.id), json=_body(pdf.id, page=6))
    assert response.status_code == 422
    assert "beyond" in response.json()["detail"]
    # The last known page is fine.
    assert (await client.post(_list_path(paper.id), json=_body(pdf.id, page=5))).status_code == 201


# ---------------------------------------------------------- PATCH /annotations/{id}
# ---------------------------------------------------------------------------


async def test_update_note_and_color_author_only(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    as_user(users["author"])
    created = (
        await client.post(_list_path(paper.id), json=_body(pdf.id, note_md="first", color="green"))
    ).json()
    annotation_id = UUID(created["id"])

    # Another member may not edit (403), nor may the admin (only the author edits).
    as_user(users["other"])
    assert (await client.patch(_path(annotation_id), json={"note_md": "hijack"})).status_code == 403
    as_user(users["admin"])
    assert (await client.patch(_path(annotation_id), json={"color": "pink"})).status_code == 403

    # The author edits note + color.
    as_user(users["author"])
    response = await client.patch(
        _path(annotation_id), json={"note_md": "second", "color": "purple"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["note_md"] == "second"
    assert body["color"] == "purple"
    assert body["can_edit"] is True

    # An absent field leaves it unchanged (only color sent -> note stays).
    response = await client.patch(_path(annotation_id), json={"color": "blue"})
    assert response.json()["note_md"] == "second"
    assert response.json()["color"] == "blue"

    # An explicit null clears the note.
    response = await client.patch(_path(annotation_id), json={"note_md": None})
    assert response.status_code == 200
    assert response.json()["note_md"] is None

    # rects/quote/page are immutable: carried in the body, they change nothing.
    response = await client.patch(
        _path(annotation_id),
        json={"note_md": "third", "rects": [{"x0": 0, "y0": 0, "x1": 1, "y1": 1}], "page": 9},
    )
    assert response.status_code == 200
    assert response.json()["rects"] == [RECT]
    assert response.json()["page"] == 2
    assert response.json()["quote"] == "multi-head attention"

    # Unknown annotation -> 404.
    assert (await client.patch(_path(UNKNOWN), json={"note_md": "x"})).status_code == 404
    # Schema-level: note too long, color off the palette.
    assert (
        await client.patch(_path(annotation_id), json={"note_md": "x" * 10_001})
    ).status_code == 422
    assert (await client.patch(_path(annotation_id), json={"color": "orange"})).status_code == 422


# --------------------------------------------------------- DELETE /annotations/{id}
# ---------------------------------------------------------------------------


async def test_delete_author_or_admin_only(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    pdf = await _pdf(db, paper.id)
    as_user(users["author"])
    created = (await client.post(_list_path(paper.id), json=_body(pdf.id))).json()
    annotation_id = UUID(created["id"])

    as_user(users["other"])  # another member may not delete
    assert (await client.delete(_path(annotation_id))).status_code == 403
    assert (await client.get(_list_path(paper.id))).json()["current"]

    as_user(users["admin"])  # the admin may
    assert (await client.delete(_path(annotation_id))).status_code == 204
    assert (await client.get(_list_path(paper.id))).json()["current"] == []

    # Unknown annotation -> 404; deleting twice -> 404.
    assert (await client.delete(_path(UNKNOWN))).status_code == 404
    assert (await client.delete(_path(annotation_id))).status_code == 404

    # The author may delete their own.
    as_user(users["author"])
    created = (await client.post(_list_path(paper.id), json=_body(pdf.id, page=3))).json()
    assert (await client.delete(_path(UUID(created["id"])))).status_code == 204


# ------------------------------------------- PaperDetail.reader / annotation_count
# ---------------------------------------------------------------------------


async def test_paper_detail_reader_and_annotation_count(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    as_user(users["author"])
    detail = (await client.get(f"/api/v1/papers/{paper.id}")).json()
    assert detail["reader"] is None  # no stored PDF
    assert detail["annotation_count"] == 0

    pdf = await _pdf(db, paper.id)
    old_pdf = await _pdf(db, paper.id, created_at=datetime(2020, 1, 1, tzinfo=UTC))
    # Parsed chunks make the page count known (max page_to = 7).
    db.add(Chunk(paper_id=paper.id, ordinal=0, text="p1", page_from=1, page_to=3))
    db.add(Chunk(paper_id=paper.id, ordinal=1, text="p2", page_from=4, page_to=7))
    await _annotation(db, paper.id, pdf.id, users["author"].id, page=1)
    await _annotation(db, paper.id, pdf.id, users["author"].id, page=2)
    await _annotation(db, paper.id, old_pdf.id, users["author"].id, page=1)
    await db.flush()

    detail = (await client.get(f"/api/v1/papers/{paper.id}")).json()
    assert detail["reader"] == {
        "artifact_id": str(pdf.id),
        "mime": "application/pdf",
        "page_count": 7,
    }
    assert detail["annotation_count"] == 3  # across all the paper's PDFs

    # A PDF on a never-parsed paper: page_count stays None.
    other_paper = await _paper(db)
    await _pdf(db, other_paper.id)
    detail = (await client.get(f"/api/v1/papers/{other_paper.id}")).json()
    assert detail["reader"]["artifact_id"] is not None
    assert detail["reader"]["page_count"] is None


async def test_upload_making_another_pdf_current_moves_annotations_to_other_pdfs(
    db: AsyncSession,
    users: dict[str, AuthenticatedUser],
    as_user: Callable[[AuthenticatedUser], None],
    client: httpx.AsyncClient,
) -> None:
    paper = await _paper(db)
    old_pdf = await _pdf(db, paper.id, created_at=datetime(2020, 1, 1, tzinfo=UTC))
    as_user(users["author"])
    await client.post(_list_path(paper.id), json=_body(old_pdf.id, page=1))
    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current_artifact_id == old_pdf.id
    assert len(payload.current) == 1 and payload.other_pdfs == []

    # A new upload becomes the current PDF; the old PDF keeps its artifact and annotations.
    upload = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("paper.pdf", PDF_BYTES, "application/pdf")},
    )
    assert upload.status_code == 200
    new_artifact_id = UUID(upload.json()["artifact"]["id"])
    assert new_artifact_id != old_pdf.id
    assert upload.json()["paper"]["reader"]["artifact_id"] == str(new_artifact_id)
    assert upload.json()["paper"]["annotation_count"] == 1

    payload = PaperAnnotationsResponse.model_validate(
        (await client.get(_list_path(paper.id))).json()
    )
    assert payload.current_artifact_id == new_artifact_id
    assert payload.current == []
    assert [a.artifact_id for a in payload.other_pdfs] == [old_pdf.id]
    detail = (await client.get(f"/api/v1/papers/{paper.id}")).json()
    assert detail["reader"]["artifact_id"] == str(new_artifact_id)
    assert detail["annotation_count"] == 1
