"""Model tests for the T1 schema, run against the worktree's migrated test Postgres.

Each test runs inside the ``db_session`` fixture's transaction, which is rolled back after the
test, so nothing here persists.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SettingKey,
    SourceName,
    UserRole,
)
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import IdKind
from paperz.models.ops import ExternalCache, RateLimitBucket, Setting
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAlias, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, QueueState, StepTiming
from paperz.models.users import ApiToken, Invite, User, UserPaperState


async def make_user(db_session: AsyncSession, email: str = "alice@example.com") -> User:
    user = User(
        email=email, password_hash="argon2id$placeholder", name="Alice", role=UserRole.ADMIN
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def make_paper(db_session: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


@pytest.mark.db
async def test_every_table_accepts_a_row_and_round_trips(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    invite = Invite(
        token="tok123",
        email="bob@example.com",
        role=UserRole.MEMBER,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    token = ApiToken(user_id=user.id, hash="sha256-of-token", name="ci")
    paper = await make_paper(
        db_session,
        title="Graph neural networks",
        abstract="We study ...",
        year=2021,
        venue="ICLR",
        doi="10.1234/abc",
        citation_key="smith2021graph",
        is_seed=True,
        min_depth=0,
        added_by=user.id,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.FOUND,
        field_sources={"abstract": SourceName.S2, "venue": SourceName.CROSSREF},
        last_completed_step=StepName.PDF_SEARCH,
    )
    other = await make_paper(db_session, title="Cited paper", discovered_from=paper.id)
    author = Author(name="Alice Smith", s2_author_id="12345", orcid="0000-0001-2345-6789")
    db_session.add_all([invite, token, author])
    await db_session.flush()
    db_session.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=0))
    db_session.add(PaperAlias(paper_id=paper.id, kind=IdKind.DOI, value="10.1234/old"))
    db_session.add(
        Artifact(
            paper_id=paper.id,
            kind=ArtifactKind.PDF,
            storage_key="pdf/ab/cd/x.pdf",
            sha256="ab" * 32,
            mime="application/pdf",
            source=SourceName.UNPAYWALL,
            created_by=user.id,
        )
    )
    db_session.add(
        Citation(
            citing_id=paper.id, cited_id=other.id, raw_reference=None, sources=[SourceName.S2.value]
        )
    )
    run = ExplorationRun(
        seed_paper_id=paper.id,
        max_depth=2,
        state=ExplorationRunState.ACTIVE,
        counts={"discovered": 3},
    )
    db_session.add(run)
    await db_session.flush()
    item = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.RESUME_AFTER_PDF,
        steps=[StepName.PARSE, StepName.EXPLORE],
        priority=90,
        depth=1,
        exploration_run_id=run.id,
        state=QueueItemState.RUNNING,
        current_step=StepName.PARSE,
        start_step=StepName.PARSE,
        attempts=2,
        last_error="boom",
        enqueued_by=user.id,
        not_before=datetime.now(UTC) + timedelta(seconds=30),
        heartbeat_at=datetime.now(UTC),
    )
    db_session.add(item)
    await db_session.flush()
    timing = StepTiming(
        queue_item_id=item.id,
        paper_id=paper.id,
        step=StepName.RESOLVE,
        model=None,
        duration_ms=1234,
    )
    db_session.add_all([timing, UserPaperState(user_id=user.id, paper_id=paper.id)])
    db_session.add(
        ExternalCache(
            key="GET https://api.example.com/x",
            response={"status": 200, "body": "{}"},
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    db_session.add(RateLimitBucket(source=SourceName.S2, tokens=0.5))
    await db_session.flush()

    # Real database round-trip: expire everything and re-select (ids captured first: accessing
    # an expired attribute would lazy-load synchronously and fail in async context).
    paper_id, item_id, run_id, other_id, user_id = paper.id, item.id, run.id, other.id, user.id
    db_session.expire_all()
    loaded_paper = (
        await db_session.execute(select(Paper).where(Paper.id == paper_id))
    ).scalar_one()
    assert loaded_paper.status == PaperStatus.NEEDS_PDF
    assert loaded_paper.pdf_status == PdfStatus.FOUND
    assert loaded_paper.last_completed_step == StepName.PDF_SEARCH
    assert loaded_paper.field_sources == {"abstract": "s2", "venue": "crossref"}
    assert loaded_paper.is_seed is True
    assert loaded_paper.min_depth == 0
    assert isinstance(loaded_paper.id, uuid.UUID)
    assert loaded_paper.created_at is not None and loaded_paper.updated_at is not None

    loaded_item = (
        await db_session.execute(select(QueueItem).where(QueueItem.id == item_id))
    ).scalar_one()
    assert loaded_item.state == QueueItemState.RUNNING
    assert loaded_item.kind == QueueItemKind.RESUME_AFTER_PDF
    assert loaded_item.current_step == StepName.PARSE
    assert loaded_item.start_step == StepName.PARSE
    assert loaded_item.steps == [StepName.PARSE, StepName.EXPLORE]
    assert loaded_item.attempts == 2
    assert loaded_item.last_error == "boom"
    assert loaded_item.enqueued_by == user_id
    assert loaded_item.exploration_run_id == run_id

    loaded_citation = (
        await db_session.execute(select(Citation).where(Citation.citing_id == paper_id))
    ).scalar_one()
    assert loaded_citation.cited_id == other_id
    assert loaded_citation.sources == [SourceName.S2.value]
    assert loaded_citation.contexts == {}

    loaded_run = (
        await db_session.execute(select(ExplorationRun).where(ExplorationRun.id == run_id))
    ).scalar_one()
    assert loaded_run.state == ExplorationRunState.ACTIVE
    assert loaded_run.counts == {"discovered": 3}

    loaded_state = (await db_session.execute(select(UserPaperState))).scalar_one()
    assert loaded_state.read_status.value == "unread"
    assert loaded_state.starred is False


@pytest.mark.db
async def test_server_defaults(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    item = QueueItem(paper_id=paper.id)
    db_session.add(item)
    await db_session.flush()
    paper_id, item_id = paper.id, item.id
    db_session.expire_all()
    loaded_paper = (
        await db_session.execute(select(Paper).where(Paper.id == paper_id))
    ).scalar_one()
    assert loaded_paper.status == PaperStatus.QUEUED
    assert loaded_paper.pdf_status == PdfStatus.UNKNOWN
    assert loaded_paper.is_seed is False
    assert loaded_paper.min_depth == 0
    assert loaded_paper.id is not None and loaded_paper.created_at is not None
    loaded_item = (
        await db_session.execute(select(QueueItem).where(QueueItem.id == item_id))
    ).scalar_one()
    assert loaded_item.state == QueueItemState.QUEUED
    assert loaded_item.kind == QueueItemKind.PROCESS
    assert loaded_item.attempts == 0
    assert loaded_item.steps is None
    assert loaded_item.enqueued_at is not None


@pytest.mark.db
@pytest.mark.parametrize("column", ["doi", "arxiv_id", "s2_id", "pmid", "pmcid", "citation_key"])
async def test_paper_external_id_partial_unique_indexes(
    db_session: AsyncSession, column: str
) -> None:
    value = "10.1234/dup" if column == "doi" else f"dup-{column}"
    await make_paper(db_session, **{column: value})
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(Paper(title="duplicate", **{column: value}))
            await db_session.flush()
    # NULLs are allowed repeatedly (partial index).
    db_session.add(Paper(title="null one"))
    db_session.add(Paper(title="null two"))
    await db_session.flush()


@pytest.mark.db
async def test_queue_items_single_open_item_per_paper(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    item = QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED)
    db_session.add(item)
    await db_session.flush()

    async def assert_duplicate_rejected(state: QueueItemState) -> None:
        item.state = state
        await db_session.flush()
        with pytest.raises(IntegrityError):
            async with db_session.begin_nested():
                db_session.add(QueueItem(paper_id=paper.id, state=state))
                await db_session.flush()

    # Non-terminal states hold the paper: a second open item is rejected.
    await assert_duplicate_rejected(QueueItemState.QUEUED)
    await assert_duplicate_rejected(QueueItemState.RUNNING)
    await assert_duplicate_rejected(QueueItemState.PARKED)
    # Terminal states release the paper: a new item may be enqueued.
    open_item = item
    for terminal in (QueueItemState.DONE, QueueItemState.FAILED, QueueItemState.CANCELLED):
        open_item.state = terminal
        await db_session.flush()
        open_item = QueueItem(paper_id=paper.id, state=QueueItemState.QUEUED)
        db_session.add(open_item)
        await db_session.flush()


@pytest.mark.db
async def test_citations_unique_resolved_edge_only(db_session: AsyncSession) -> None:
    citing = await make_paper(db_session, title="citing")
    cited = await make_paper(db_session, title="cited")
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"]))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(Citation(citing_id=citing.id, cited_id=cited.id))
            await db_session.flush()
    # Unresolved references (cited_id NULL) may repeat for the same citing paper.
    db_session.add(Citation(citing_id=citing.id, raw_reference="Smith et al., 2020"))
    db_session.add(Citation(citing_id=citing.id, raw_reference="Jones et al., 2021"))
    await db_session.flush()


@pytest.mark.db
async def test_author_external_ids_unique_when_present(db_session: AsyncSession) -> None:
    db_session.add(Author(name="A", orcid="0000-0002-1825-0097", s2_author_id="42"))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(Author(name="B", orcid="0000-0002-1825-0097"))
            await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(Author(name="C", s2_author_id="42"))
            await db_session.flush()
    db_session.add(Author(name="D"))
    db_session.add(Author(name="E"))
    await db_session.flush()


@pytest.mark.db
async def test_paper_aliases_unique_per_kind_value(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    db_session.add(PaperAlias(paper_id=paper.id, kind=IdKind.DOI, value="10.1/x"))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(PaperAlias(paper_id=paper.id, kind=IdKind.DOI, value="10.1/x"))
            await db_session.flush()
    # Same value under another kind is fine.
    db_session.add(PaperAlias(paper_id=paper.id, kind=IdKind.ARXIV, value="10.1/x"))
    await db_session.flush()


@pytest.mark.db
async def test_settings_table_is_writable(db_session: AsyncSession) -> None:
    setting = (
        await db_session.execute(
            select(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
        )
    ).scalar_one()
    assert setting.value == 1  # seeded 2 by migration 0002, moved to 1 by 0006 (C1)
    setting.value = 3
    await db_session.flush()
    db_session.expire_all()
    reloaded = (
        await db_session.execute(
            select(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
        )
    ).scalar_one()
    assert reloaded.value == 3


@pytest.mark.db
async def test_queue_state_singleton_seeded(db_session: AsyncSession) -> None:
    states = (await db_session.execute(select(QueueState))).scalars().all()
    assert len(states) == 1
    assert states[0].id is True
    assert states[0].paused is False
    assert states[0].concurrency == 1
