"""T45 (sprint 4): the ``AnnotationChanged`` event — payloads published by the service on
create/update/delete (through the injected ``EventPublisher``), and end-to-end delivery on the
``paperz_events`` NOTIFY channel: delivered on a real commit, not on rollback (NOTIFY only fires
when the outermost transaction commits).

The committed part uses the ``committed_db`` fixture (real engine, real commits, tracked rows
deleted again) plus an asyncpg LISTEN connection, like ``test_queue_events.py``. It also checks
that ``updated_at`` strictly advances across two committed update transactions.
"""

import asyncio
import uuid
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.annotations import service
from paperz.contracts.annotations import AnnotationAction, AnnotationColor
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import ArtifactKind, PaperStatus, SourceName, UserRole
from paperz.contracts.events import (
    EVENTS_CHANNEL,
    AnnotationChanged,
    Event,
    decode_event,
    encode_event,
)
from paperz.contracts.pipeline import EventPublisher
from paperz.core.settings import Settings
from paperz.models.annotations import Annotation
from paperz.models.papers import Artifact, Paper
from paperz.models.users import User
from paperz.queue.events import PgEventPublisher
from paperz.schemas.annotations import AnnotationCreate, AnnotationUpdate
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

CALLER = AuthenticatedUser(
    id=uuid.uuid4(),
    email="caller@example.com",
    name="Carl Caller",
    role=UserRole.MEMBER,
    via="token",
)

RECT = {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, event: Event) -> None:
        self.events.append(event)


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(title="Evented Paper", status=PaperStatus.READY, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def _pdf(db: AsyncSession, paper_id: UUID) -> Artifact:
    artifact = Artifact(
        paper_id=paper_id,
        kind=ArtifactKind.PDF,
        storage_key=f"pdf/{uuid.uuid4().hex}",
        mime="application/pdf",
        source=SourceName.UPLOAD,
    )
    db.add(artifact)
    await db.flush()
    return artifact


async def _user(db: AsyncSession) -> User:
    user = User(
        id=CALLER.id,
        email=CALLER.email,
        password_hash="not-a-real-hash",
        name=CALLER.name,
        role=CALLER.role,
    )
    db.add(user)
    await db.flush()
    return user


def _create_body(artifact_id: UUID, **overrides: object) -> AnnotationCreate:
    fields: dict[str, object] = {
        "artifact_id": artifact_id,
        "page": 2,
        "rects": [RECT],
        "quote": "multi-head attention",
        "note_md": "key point",
        "color": AnnotationColor.BLUE,
    }
    fields.update(overrides)
    return AnnotationCreate.model_validate(fields)


# ------------------------------------------------------- payloads (injected publisher)
# ---------------------------------------------------------------------------


async def test_service_publishes_annotation_changed_on_crud(db_session: AsyncSession) -> None:
    await _user(db_session)
    paper = await _paper(db_session)
    pdf = await _pdf(db_session, paper.id)
    publisher = FakePublisher()

    created = await service.create_annotation(
        db_session, paper.id, _create_body(pdf.id), CALLER, publish=publisher
    )
    assert len(publisher.events) == 1
    event = publisher.events[0]
    assert isinstance(event, AnnotationChanged)
    assert event.type == "annotation.changed"
    assert event.paper_id == paper.id
    assert event.annotation_id == created.id
    assert event.action == AnnotationAction.CREATED
    # The payload survives the NOTIFY encode/decode round trip.
    assert decode_event(encode_event(event)) == event

    updated = await service.update_annotation(
        db_session,
        created.id,
        AnnotationUpdate(note_md="edited", color=AnnotationColor.PINK),
        CALLER,
        publish=publisher,
    )
    assert updated.note_md == "edited" and updated.color == AnnotationColor.PINK
    assert publisher.events[-1] == AnnotationChanged(
        paper_id=paper.id, annotation_id=created.id, action=AnnotationAction.UPDATED
    )

    await service.delete_annotation(db_session, created.id, CALLER, publish=publisher)
    assert publisher.events[-1] == AnnotationChanged(
        paper_id=paper.id, annotation_id=created.id, action=AnnotationAction.DELETED
    )
    assert len(publisher.events) == 3


async def test_publisher_protocol_accepts_pg_publisher(db_session: AsyncSession) -> None:
    # The routes pass PgEventPublisher(session); the service only needs the EventPublisher protocol.
    publisher: EventPublisher = PgEventPublisher(db_session)
    await _user(db_session)
    paper = await _paper(db_session)
    pdf = await _pdf(db_session, paper.id)
    out = await service.create_annotation(
        db_session, paper.id, _create_body(pdf.id), CALLER, publish=publisher
    )
    row = (await db_session.execute(select(Annotation).where(Annotation.id == out.id))).scalar_one()
    assert row.quote == "multi-head attention"


# ------------------------------------ delivery on commit (real commits + LISTEN)
# ---------------------------------------------------------------------------


class Listener:
    """An asyncpg LISTEN connection collecting decoded events (see ``test_queue_events.py``)."""

    def __init__(self, conn: "asyncpg.Connection") -> None:
        self.conn = conn
        self.events: list[Event] = []

    async def start(self) -> None:
        await self.conn.execute(f"LISTEN {EVENTS_CHANNEL}")
        await self.conn.add_listener(
            EVENTS_CHANNEL,
            lambda conn, pid, channel, payload: self.events.append(decode_event(payload)),
        )

    async def drain(self, seconds: float = 0.5) -> list[Event]:
        deadline = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < deadline:
            await self.conn.execute("SELECT 1")
            await asyncio.sleep(0.01)
        return self.events


async def _make_listener(settings: Settings) -> Listener:
    dsn = settings.database_url.replace("postgresql+asyncpg", "postgresql")
    conn = await asyncpg.connect(dsn)
    listener = Listener(conn)
    await listener.start()
    return listener


async def test_events_are_delivered_on_commit_and_not_on_rollback(
    committed_db: CommittedDB, settings: Settings
) -> None:
    sm = committed_db.sm
    # Committed seed rows: the caller, a paper and its stored PDF.
    async with sm() as session, session.begin():
        session.add(
            User(
                id=CALLER.id,
                email=CALLER.email,
                password_hash="not-a-real-hash",
                name=CALLER.name,
                role=CALLER.role,
            )
        )
        paper = Paper(title="Notify Paper", status=PaperStatus.READY)
        session.add(paper)
        await session.flush()
        committed_db.paper_ids.append(paper.id)
        artifact = Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            storage_key=f"pdf/{uuid.uuid4().hex}",
            mime="application/pdf",
            source=SourceName.UPLOAD,
        )
        session.add(artifact)
        await session.flush()
        paper_id, artifact_id = paper.id, artifact.id

    listener = await _make_listener(settings)
    try:
        # A rolled-back create publishes nothing.
        async with sm() as session:
            await service.create_annotation(
                session,
                paper_id,
                _create_body(artifact_id),
                CALLER,
                publish=PgEventPublisher(session),
            )
            await session.rollback()
        assert await listener.drain(0.3) == []

        # Create -> commit: delivered.
        async with sm() as session, session.begin():
            created = await service.create_annotation(
                session,
                paper_id,
                _create_body(artifact_id),
                CALLER,
                publish=PgEventPublisher(session),
            )
        events = await listener.drain()
        assert len(events) == 1
        assert events[0] == AnnotationChanged(
            paper_id=paper_id, annotation_id=created.id, action=AnnotationAction.CREATED
        )

        # Update in its own committed transaction: delivered, and updated_at advanced.
        async with sm() as session, session.begin():
            before = (
                await session.execute(
                    select(Annotation.updated_at).where(Annotation.id == created.id)
                )
            ).scalar_one()
            updated = await service.update_annotation(
                session,
                created.id,
                AnnotationUpdate(note_md="edited"),
                CALLER,
                publish=PgEventPublisher(session),
            )
            after = updated.updated_at
        assert after > before
        events = await listener.drain()
        assert events[-1] == AnnotationChanged(
            paper_id=paper_id, annotation_id=created.id, action=AnnotationAction.UPDATED
        )

        # Delete -> commit: delivered.
        async with sm() as session, session.begin():
            await service.delete_annotation(
                session, created.id, CALLER, publish=PgEventPublisher(session)
            )
        events = await listener.drain()
        assert events[-1] == AnnotationChanged(
            paper_id=paper_id, annotation_id=created.id, action=AnnotationAction.DELETED
        )
        assert all(isinstance(e, AnnotationChanged) for e in events)
        assert [e.action for e in events if isinstance(e, AnnotationChanged)] == [
            AnnotationAction.CREATED,
            AnnotationAction.UPDATED,
            AnnotationAction.DELETED,
        ]
    finally:
        await listener.conn.close()
        async with sm() as session, session.begin():
            await session.execute(delete(User).where(User.id == CALLER.id))
