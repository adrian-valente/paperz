"""T40 (sprint 4): the ``annotations`` table (migration 0016, design §4.6/§9.3) — constraints,
cascades and the generated ``tsv``.

Each test runs inside the ``db_session`` fixture's transaction, rolled back after the test.
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.annotations import (
    MAX_NOTE_CHARS,
    MAX_QUOTE_CHARS,
    AnnotationColor,
)
from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName
from paperz.models.annotations import Annotation
from paperz.models.papers import Artifact, Paper
from paperz.models.users import User

pytestmark = pytest.mark.db

RECT = [{"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}]


async def _make_user(db_session: AsyncSession) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4().hex[:8]}@example.com",
        password_hash="argon2id$placeholder",
        name="Alice",
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def _make_paper(db_session: AsyncSession) -> Paper:
    paper = Paper(id=uuid.uuid4(), title="A Paper", status=PaperStatus.READY)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def _make_pdf_artifact(db_session: AsyncSession, paper_id: uuid.UUID) -> Artifact:
    artifact = Artifact(
        id=uuid.uuid4(),
        paper_id=paper_id,
        kind=ArtifactKind.PDF,
        storage_key=f"pdf/{uuid.uuid4().hex}",
        mime="application/pdf",
        source=SourceName.UPLOAD,
    )
    db_session.add(artifact)
    await db_session.flush()
    return artifact


async def _make_annotation(
    db_session: AsyncSession,
    paper_id: uuid.UUID,
    artifact_id: uuid.UUID,
    user_id: uuid.UUID,
    **overrides: object,
) -> Annotation:
    fields: dict[str, Any] = {
        "id": uuid.uuid4(),
        "paper_id": paper_id,
        "artifact_id": artifact_id,
        "user_id": user_id,
        "page": 3,
        "rects": RECT,
        "quote": "multi-head attention",
        "note_md": None,
        "color": AnnotationColor.YELLOW,
    }
    fields.update(overrides)
    annotation = Annotation(**fields)
    db_session.add(annotation)
    await db_session.flush()
    return annotation


async def _count_annotations(db_session: AsyncSession) -> int:
    return int((await db_session.execute(text("SELECT count(*) FROM annotations"))).scalar_one())


@pytest.mark.db
async def test_insert_generates_tsv_and_default_color(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    annotation = await _make_annotation(
        db_session, paper.id, artifact.id, user.id, note_md="key point"
    )
    row = (
        await db_session.execute(
            text("SELECT tsv, color, page, rects FROM annotations WHERE id = :id"),
            {"id": annotation.id},
        )
    ).one()
    tsv = str(row[0])
    assert "'multi-head':" in tsv and "'attent':" in tsv  # quote
    assert "'key':" in tsv and "'point':" in tsv  # note
    assert row[1] == "yellow"  # server default when omitted is exercised below
    assert row[2] == 3
    assert row[3] == RECT
    # Color default: insert without color.
    await db_session.execute(
        text(
            "INSERT INTO annotations (paper_id, artifact_id, user_id, page, rects, quote) "
            "VALUES (:p, :a, :u, 1, CAST(:r AS jsonb), 'q')"
        ),
        {"p": paper.id, "a": artifact.id, "u": user.id, "r": json.dumps(RECT)},
    )
    color = (
        await db_session.execute(
            text("SELECT color FROM annotations WHERE paper_id = :p AND page = 1"),
            {"p": paper.id},
        )
    ).scalar_one()
    assert color == "yellow"


@pytest.mark.db
async def test_note_null_tsv_from_quote_only(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    annotation = await _make_annotation(db_session, paper.id, artifact.id, user.id)
    tsv = str(
        (
            await db_session.execute(
                text("SELECT tsv FROM annotations WHERE id = :id"), {"id": annotation.id}
            )
        ).scalar_one()
    )
    assert "'attent':" in tsv and "'key'" not in tsv


@pytest.mark.db
async def test_page_must_be_at_least_1(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _make_annotation(db_session, paper.id, artifact.id, user.id, page=0)


@pytest.mark.db
async def test_rects_must_be_a_non_empty_json_array(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    # (a non-empty array of anything is allowed at the DB level — rect *contents* are
    # validated by the API contract's NormalizedRect, not by the CHECK)
    bad_rects_values: list[Any] = [[], {}, "not-an-array", 5]
    for bad_rects in bad_rects_values:
        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                await _make_annotation(
                    db_session,
                    paper.id,
                    artifact.id,
                    user.id,
                    rects=bad_rects,
                )


@pytest.mark.db
async def test_quote_and_note_length_limits(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    # At the limit: allowed.
    await _make_annotation(
        db_session,
        paper.id,
        artifact.id,
        user.id,
        quote="q" * MAX_QUOTE_CHARS,
        note_md="n" * MAX_NOTE_CHARS,
    )
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _make_annotation(
                db_session, paper.id, artifact.id, user.id, quote="q" * (MAX_QUOTE_CHARS + 1)
            )
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await _make_annotation(
                db_session, paper.id, artifact.id, user.id, note_md="n" * (MAX_NOTE_CHARS + 1)
            )


@pytest.mark.db
async def test_user_id_is_required(db_session: AsyncSession) -> None:
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await db_session.execute(
                text(
                    "INSERT INTO annotations (paper_id, artifact_id, page, rects, quote) "
                    "VALUES (:p, :a, 1, :r, 'q')"
                ),
                {"p": paper.id, "a": artifact.id, "r": json.dumps(RECT)},
            )


@pytest.mark.db
async def test_deleting_paper_artifact_or_user_cascades(db_session: AsyncSession) -> None:
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    await _make_annotation(db_session, paper.id, artifact.id, user.id)
    assert await _count_annotations(db_session) == 1
    await db_session.execute(text("DELETE FROM artifacts WHERE id = :id"), {"id": artifact.id})
    assert await _count_annotations(db_session) == 0

    await _make_annotation(
        db_session, paper.id, (await _make_pdf_artifact(db_session, paper.id)).id, user.id
    )
    assert await _count_annotations(db_session) == 1
    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
    assert await _count_annotations(db_session) == 0

    await _make_annotation(
        db_session,
        paper.id,
        (await _make_pdf_artifact(db_session, paper.id)).id,
        (await _make_user(db_session)).id,
    )
    assert await _count_annotations(db_session) == 1
    await db_session.execute(text("DELETE FROM papers WHERE id = :id"), {"id": paper.id})
    assert await _count_annotations(db_session) == 0


@pytest.mark.db
async def test_color_enum_values_match_the_contract(db_session: AsyncSession) -> None:
    labels = [
        str(row[0])
        for row in (
            await db_session.execute(
                text(
                    "SELECT e.enumlabel FROM pg_enum e "
                    "JOIN pg_type t ON t.oid = e.enumtypid "
                    "JOIN pg_namespace n ON n.oid = t.typnamespace "
                    "WHERE n.nspname = 'public' AND t.typname = 'annotation_color' "
                    "ORDER BY e.enumsortorder"
                )
            )
        )
    ]
    assert labels == [member.value for member in AnnotationColor]
    # Every color is accepted.
    user = await _make_user(db_session)
    paper = await _make_paper(db_session)
    artifact = await _make_pdf_artifact(db_session, paper.id)
    for color in AnnotationColor:
        annotation = await _make_annotation(db_session, paper.id, artifact.id, user.id, color=color)
        assert annotation.color == color
