"""T33 service tests: label pools, labels, merges, paper labels, library filters and the
labelling backfill (planning/2026-11-30-sprint-3.md T33).

Each test runs inside the ``db_session`` fixture's transaction, rolled back after the test.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    UserRole,
)
from paperz.contracts.events import Event, LabelCreated, ReviewPageUpdated
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewAuthor,
    ReviewTrigger,
)
from paperz.contracts.pipeline import Priority, StepName
from paperz.labels import service
from paperz.labels.service import LabelsError
from paperz.models.analysis import PaperClassification, PaperType
from paperz.models.labels import Label, LabelAlias, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.models.users import User
from paperz.schemas.analysis import ClassificationBasis
from paperz.schemas.labels import (
    LabelCreate,
    LabelPoolCreate,
    LabelPoolUpdate,
    LabelUpdate,
    PaperLabelAddRequest,
)
from paperz.schemas.papers import PaperListItem

pytestmark = pytest.mark.db


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, event: Event) -> None:
        self.events.append(event)


# --------------------------------------------------------------------------- helpers
# ---------------------------------------------------------------------------


async def make_user(db_session: AsyncSession, email: str = "alice@example.com") -> User:
    user = User(
        email=email, password_hash="argon2id$placeholder", name="Alice", role=UserRole.ADMIN
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def make_paper(db_session: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    kwargs.setdefault("status", PaperStatus.READY)
    kwargs.setdefault("pdf_status", PdfStatus.FOUND)
    paper = Paper(title=title, **kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def make_pool(db_session: AsyncSession, name: str = "Topics", **kwargs: Any) -> LabelPool:
    kwargs.setdefault("description", f"{name} pool")
    pool = LabelPool(name=name, **kwargs)
    db_session.add(pool)
    await db_session.flush()
    return pool


async def make_label(db_session: AsyncSession, pool: LabelPool, name: str, **kwargs: Any) -> Label:
    kwargs.setdefault("created_by", LabelCreatedBy.LLM)
    label = Label(pool_id=pool.id, name=name, **kwargs)
    db_session.add(label)
    await db_session.flush()
    return label


async def make_paper_label(
    db_session: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
    confidence: float | None = None,
    rationale: str | None = None,
    prompt_version: str | None = "label_paper@v1",
    **kwargs: Any,
) -> PaperLabel:
    row = PaperLabel(
        paper_id=paper.id,
        label_id=label.id,
        source=source,
        rejected=rejected,
        confidence=confidence,
        rationale=rationale,
        prompt_version=prompt_version,
        **kwargs,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def make_labelling(
    db_session: AsyncSession,
    paper: Paper,
    pool: LabelPool,
    *,
    stale: bool = False,
    pool_version: int | None = 1,
    prompt_version: str | None = "label_paper@v1",
    model: str = "mistral-large-4",
) -> PaperPoolLabeling:
    row = PaperPoolLabeling(
        paper_id=paper.id,
        pool_id=pool.id,
        model=model,
        prompt_version=prompt_version,
        pool_version=pool_version,
        stale=stale,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def make_review_page(
    db_session: AsyncSession, label: Label, content_md: str = "# Page", **kwargs: Any
) -> ReviewPage:
    page = ReviewPage(label_id=label.id, content_md=content_md, **kwargs)
    db_session.add(page)
    await db_session.flush()
    return page


async def make_paper_type(db_session: AsyncSession, key: str, version: int = 1) -> PaperType:
    # Custom keys: the seven default types are already seeded active at version 1.
    row = PaperType(
        key=key,
        name=key.title(),
        description=f"{key} paper",
        summary_schema={"type": "object", "properties": {}},
        summary_instructions=f"Summarize as a {key} paper.",
        secondary_fields=[],
        version=version,
        active=True,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def make_classification(
    db_session: AsyncSession,
    paper: Paper,
    paper_type: PaperType,
    *,
    source: ClassificationSource = ClassificationSource.LLM,
) -> PaperClassification:
    row = PaperClassification(
        paper_id=paper.id,
        primary_type_id=paper_type.id,
        source=source,
        confidence=0.9,
        paper_type_version=paper_type.version,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def current_label_prompt_version(db_session: AsyncSession) -> str:
    from paperz.pipeline.steps.analyze.currency import session_prompt_version

    return await session_prompt_version(db_session, LlmTask.LABEL_PAPER)


def _item(paper: Paper) -> PaperListItem:
    from paperz.queue.service import list_item

    return list_item(paper, [])


async def _paper_ids(db_session: AsyncSession, fragment: Any) -> set[UUID]:
    return {
        row.id for row in (await db_session.execute(select(Paper).where(fragment))).scalars().all()
    }


# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


async def test_create_pool_starts_empty_at_version_1(db_session: AsyncSession) -> None:
    pool = await service.create_pool(
        db_session,
        LabelPoolCreate(name="Topics", description="d", guidance="g", max_labels_per_paper=3),
    )
    assert pool.version == 1
    assert pool.label_count == 0
    assert pool.archived_at is None
    assert pool.max_labels_per_paper == 3


async def test_create_pool_name_collision_is_case_insensitive(
    db_session: AsyncSession,
) -> None:
    await make_pool(db_session, name="Topics")
    with pytest.raises(LabelsError) as exc:
        await service.create_pool(db_session, LabelPoolCreate(name="TOPICS"))
    assert exc.value.status_code == 409


async def test_archived_pool_frees_its_name(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session, name="Topics")
    archived = await service.archive_pool(db_session, pool.id)
    assert archived.archived_at is not None
    again = await service.create_pool(db_session, LabelPoolCreate(name="topics"))
    assert again.name == "topics"


async def test_list_pools_active_first_then_archived_by_name(db_session: AsyncSession) -> None:
    # R3: migration 0015 seeds a "My labels" pool into the migrated test database; drop it inside
    # this test's rolled-back transaction so the exact-list assertions below stay meaningful.
    await db_session.execute(delete(LabelPool).where(LabelPool.name == "My labels"))
    zeta = await make_pool(db_session, name="Zeta")
    await make_pool(db_session, name="alpha")
    old = await make_pool(db_session, name="Old")
    await service.archive_pool(db_session, old.id)
    await make_label(db_session, zeta, "L1")

    active = await service.list_pools(db_session, include_archived=False)
    assert [p.name for p in active] == ["alpha", "Zeta"]
    assert active[1].label_count == 1
    all_pools = await service.list_pools(db_session, include_archived=True)
    assert [p.name for p in all_pools] == ["alpha", "Zeta", "Old"]
    assert all_pools[2].archived_at is not None


async def test_update_pool_description_bumps_version_and_marks_labellings_stale(
    db_session: AsyncSession,
) -> None:
    pool = await make_pool(db_session, name="Topics", description="old")
    paper = await make_paper(db_session)
    await make_labelling(db_session, paper, pool, pool_version=1)

    updated = await service.update_pool(
        db_session, pool.id, LabelPoolUpdate(description="new", max_labels_per_paper=7)
    )
    assert updated.version == 2
    assert updated.max_labels_per_paper == 7
    labelling = (
        await db_session.execute(
            select(PaperPoolLabeling)
            .where(PaperPoolLabeling.paper_id == paper.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert labelling.stale is True

    # A name-only change does not bump the version.
    updated = await service.update_pool(db_session, pool.id, LabelPoolUpdate(name="Renamed"))
    assert updated.version == 2
    assert updated.name == "Renamed"
    # Setting the same description again does not bump either.
    updated = await service.update_pool(db_session, pool.id, LabelPoolUpdate(description="new"))
    assert updated.version == 2


async def test_update_pool_404_and_409(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session, name="Topics")
    other = await make_pool(db_session, name="Other")
    with pytest.raises(LabelsError) as exc:
        await service.update_pool(db_session, UUID(int=42), LabelPoolUpdate(name="x"))
    assert exc.value.status_code == 404
    with pytest.raises(LabelsError) as exc:
        await service.update_pool(db_session, pool.id, LabelPoolUpdate(name="OTHER"))
    assert exc.value.status_code == 409
    await service.archive_pool(db_session, other.id)
    with pytest.raises(LabelsError) as exc:
        await service.update_pool(db_session, other.id, LabelPoolUpdate(name="x"))
    assert exc.value.status_code == 409


# ------------------------------------------------------------------ labels: create/list/rename
# ---------------------------------------------------------------------------


async def test_create_label_human_embedding_null_and_event(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    publisher = FakePublisher()
    label = await service.create_label(
        db_session,
        LabelCreate(pool_id=pool.id, name="Diffusion", description="d"),
        user.id,
        publish=publisher,
    )
    assert label.created_by == LabelCreatedBy.USER
    assert label.aliases == [] and label.paper_count == 0
    row = await db_session.get(Label, label.id)
    assert row is not None
    await db_session.refresh(row)
    assert row.embedding is None and row.embedding_model is None
    assert len(publisher.events) == 1
    event = publisher.events[0]
    assert isinstance(event, LabelCreated)
    assert event.label_id == label.id and event.created_by == LabelCreatedBy.USER


async def test_create_label_collisions_against_names_and_aliases(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    await make_label(db_session, pool, "GNN")
    aliased = await make_label(db_session, pool, "Graph nets")
    db_session.add(LabelAlias(label_id=aliased.id, pool_id=pool.id, alias="graph neural"))
    await db_session.flush()
    for name in ("gnn", "Graph Neural"):
        with pytest.raises(LabelsError) as exc:
            await service.create_label(db_session, LabelCreate(pool_id=pool.id, name=name), user.id)
        assert exc.value.status_code == 409
    with pytest.raises(LabelsError) as exc:
        await service.create_label(db_session, LabelCreate(pool_id=UUID(int=7), name="x"), user.id)
    assert exc.value.status_code == 404
    archived = await make_pool(db_session, name="Old")
    await service.archive_pool(db_session, archived.id)
    with pytest.raises(LabelsError) as exc:
        await service.create_label(db_session, LabelCreate(pool_id=archived.id, name="x"), user.id)
    assert exc.value.status_code == 409


async def test_list_pool_labels_counts_aliases_and_merged(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    other_pool = await make_pool(db_session, name="Other")
    a = await make_label(db_session, pool, "Alpha")
    b = await make_label(db_session, pool, "Beta")
    merged = await make_label(db_session, pool, "Merged")
    merged.merged_into = a.id
    db_session.add(LabelAlias(label_id=a.id, pool_id=pool.id, alias="old alpha"))
    paper = await make_paper(db_session)
    await make_paper_label(db_session, paper, a, confidence=0.9)
    await make_paper_label(db_session, paper, b, source=PaperLabelSource.HUMAN)
    rejected_paper = await make_paper(db_session, title="rejected")
    # A rejected human row next to an LLM row: the label is not effective there.
    await make_paper_label(db_session, rejected_paper, a, confidence=0.8)
    await make_paper_label(
        db_session, rejected_paper, a, source=PaperLabelSource.HUMAN, rejected=True
    )
    await make_paper_label(db_session, rejected_paper, b)
    await make_paper_label(db_session, await make_paper(db_session), merged)
    await make_label(db_session, other_pool, "Elsewhere")
    await db_session.flush()

    items = await service.list_pool_labels(db_session, pool.id, include_merged=False)
    assert [i.name for i in items] == ["Alpha", "Beta"]
    alpha_out = items[0]
    assert alpha_out.aliases == ["old alpha"]
    assert alpha_out.paper_count == 1  # the rejected paper does not count
    assert items[1].paper_count == 2  # llm row + human row on different papers
    with_merged = await service.list_pool_labels(db_session, pool.id, include_merged=True)
    assert [i.name for i in with_merged] == ["Alpha", "Beta", "Merged"]
    with pytest.raises(LabelsError) as exc:
        await service.list_pool_labels(db_session, UUID(int=9), include_merged=False)
    assert exc.value.status_code == 404


async def test_list_recent_labels_newest_first_paginated(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(5):
        label = await make_label(db_session, pool, f"L{i:02d}")
        label.created_at = base + timedelta(seconds=i)
    await db_session.flush()
    page1 = await service.list_recent_labels(db_session, offset=0, limit=2)
    assert [i.name for i in page1.items] == ["L04", "L03"]
    assert page1.next_cursor == "2"
    page2 = await service.list_recent_labels(db_session, offset=2, limit=2)
    assert [i.name for i in page2.items] == ["L02", "L01"]
    assert page2.next_cursor == "4"
    page3 = await service.list_recent_labels(db_session, offset=4, limit=2)
    assert [i.name for i in page3.items] == ["L00"]
    assert page3.next_cursor is None
    for item in page1.items:
        assert item.created_by == LabelCreatedBy.LLM


async def test_update_label_rename_keeps_alias_and_drops_embedding(
    db_session: AsyncSession,
) -> None:
    pool = await make_pool(db_session)
    label = await make_label(
        db_session, pool, "Old name", embedding=[0.1] * 1024, embedding_model="mistral-embed"
    )
    page = await make_review_page(db_session, label, content_md="# old")
    updated = await service.update_label(db_session, label.id, LabelUpdate(name="New name"))
    assert updated.name == "New name"
    assert updated.aliases == ["Old name"]
    row = await db_session.get(Label, label.id)
    assert row is not None
    await db_session.refresh(row)
    assert row.embedding is None and row.embedding_model is None
    page_now = await db_session.get(ReviewPage, label.id)
    assert page_now is not None
    await db_session.refresh(page_now)
    # A rename is cosmetic for the review page: no paid full rebuild is scheduled.
    assert page_now.needs_full_rebuild is False
    await db_session.refresh(page)
    assert page.content_md == "# old"  # rename does not touch the page content


async def test_update_label_describe_and_collisions(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "A", embedding=[0.1] * 1024)
    await make_label(db_session, pool, "B")
    updated = await service.update_label(db_session, label.id, LabelUpdate(description="new desc"))
    assert updated.description == "new desc"
    row = await db_session.get(Label, label.id)
    assert row is not None
    await db_session.refresh(row)
    assert row.embedding is None
    with pytest.raises(LabelsError) as exc:
        await service.update_label(db_session, label.id, LabelUpdate(name="b"))
    assert exc.value.status_code == 409
    with pytest.raises(LabelsError) as exc:
        await service.update_label(db_session, UUID(int=3), LabelUpdate(name="x"))
    assert exc.value.status_code == 404
    merged = await make_label(db_session, pool, "C")
    target = await make_label(db_session, pool, "D")
    merged.merged_into = target.id
    await db_session.flush()
    await db_session.refresh(merged)
    with pytest.raises(LabelsError) as exc:
        await service.update_label(db_session, merged.id, LabelUpdate(name="x"))
    assert exc.value.status_code == 409


async def test_get_label_detail_papers_paginated(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "L")
    papers = [await make_paper(db_session, title=f"P{i}") for i in range(3)]
    base = datetime(2026, 1, 1, tzinfo=UTC)
    await make_paper_label(
        db_session,
        papers[0],
        label,
        confidence=0.9,
        rationale="r",
        prompt_version="label_paper@v1|basis=abstract",
        created_at=base,
    )
    await make_paper_label(
        db_session,
        papers[1],
        label,
        source=PaperLabelSource.HUMAN,
        created_at=base + timedelta(seconds=1),
    )
    await make_paper_label(
        db_session,
        papers[2],
        label,
        source=PaperLabelSource.HUMAN,
        rejected=True,
        created_at=base + timedelta(seconds=2),
    )
    detail = await service.get_label(db_session, label.id, offset=0, limit=2)
    assert detail.label.id == label.id
    assert len(detail.papers) == 2
    assert detail.next_cursor == "2"
    assert {p.rejected for p in detail.papers} == {True, False}
    detail2 = await service.get_label(db_session, label.id, offset=2, limit=2)
    assert len(detail2.papers) == 1
    assert detail2.next_cursor is None
    llm_entry = detail2.papers[0]
    assert llm_entry.source == PaperLabelSource.LLM
    assert llm_entry.confidence == 0.9
    assert llm_entry.basis == ClassificationBasis.ABSTRACT
    assert llm_entry.paper.title == "P0"
    with pytest.raises(LabelsError) as exc:
        await service.get_label(db_session, UUID(int=5), offset=0, limit=10)
    assert exc.value.status_code == 404


# --------------------------------------------------------------------------- merge
# ---------------------------------------------------------------------------


async def test_merge_repoints_rows_aliases_and_merged_into(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    z = await make_label(db_session, pool, "Z")
    z.merged_into = x.id  # previously merged into X
    db_session.add(LabelAlias(label_id=x.id, pool_id=pool.id, alias="x-old"))
    db_session.add(LabelAlias(label_id=y.id, pool_id=pool.id, alias="y-alias"))
    paper = await make_paper(db_session)
    # Both labels on one paper: X llm conf 0.95, Y llm conf 0.5 -> Y keeps the higher confidence.
    await make_paper_label(db_session, paper, x, confidence=0.95, rationale="from x")
    await make_paper_label(db_session, paper, y, confidence=0.5, rationale="from y")
    other = await make_paper(db_session, title="other")
    await make_paper_label(db_session, other, x, confidence=0.7)  # repointed to Y
    await db_session.flush()

    result = await service.merge_label(db_session, x.id, y.id, user.id)
    assert result.id == y.id
    assert set(result.aliases) == {"y-alias", "x-old", "X"}
    assert result.paper_count == 2
    x_row = await db_session.get(Label, x.id)
    await db_session.refresh(x_row)
    assert x_row is not None and x_row.merged_into == y.id
    z_row = await db_session.get(Label, z.id)
    await db_session.refresh(z_row)
    assert z_row is not None and z_row.merged_into == y.id  # chained merge repointed

    rows = (
        (
            await db_session.execute(
                select(PaperLabel)
                .order_by(PaperLabel.paper_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert {r.label_id for r in rows} == {y.id}
    by_paper = {r.paper_id: r for r in rows}
    # conflict on `paper`: Y's row kept, higher confidence from X wins
    assert by_paper[paper.id].source is PaperLabelSource.LLM
    assert by_paper[paper.id].confidence == 0.95
    assert by_paper[paper.id].rationale == "from x"
    assert by_paper[other.id].confidence == 0.7
    # X's aliases moved to Y, none left on X
    x_aliases = (
        (
            await db_session.execute(
                select(LabelAlias)
                .where(LabelAlias.label_id == x.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert x_aliases == []


async def test_merge_human_rows_win_over_rejected(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    p1 = await make_paper(db_session, title="p1")
    p2 = await make_paper(db_session, title="p2")
    # p1: X human non-rejected, Y human rejected -> Y becomes non-rejected.
    await make_paper_label(db_session, p1, x, source=PaperLabelSource.HUMAN, rejected=False)
    await make_paper_label(db_session, p1, y, source=PaperLabelSource.HUMAN, rejected=True)
    # p2: X human rejected, Y human non-rejected -> Y stays non-rejected.
    await make_paper_label(db_session, p2, x, source=PaperLabelSource.HUMAN, rejected=True)
    await make_paper_label(db_session, p2, y, source=PaperLabelSource.HUMAN, rejected=False)
    await db_session.flush()

    await service.merge_label(db_session, x.id, y.id, user.id)
    rows = {
        r.paper_id: r
        for r in (
            await db_session.execute(select(PaperLabel).execution_options(populate_existing=True))
        )
        .scalars()
        .all()
    }
    assert rows[p1.id].rejected is False and rows[p1.id].label_id == y.id
    assert rows[p2.id].rejected is False and rows[p2.id].label_id == y.id


async def test_merge_source_page_becomes_target_page_when_target_has_none(
    db_session: AsyncSession,
) -> None:
    """R2: when X had a review page and Y has none, the merge gives Y X's content as its page via
    a `merge` revision, flagged for a full rebuild on Y's next manual update."""
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    x_page = await make_review_page(db_session, x, content_md="# X review")
    db_session.add(
        ReviewPageRevision(
            label_id=x.id,
            content_md="# X v1",
            author=ReviewAuthor.LLM,
            trigger=ReviewTrigger.MANUAL,
            model="mistral-large-4",
        )
    )
    await db_session.flush()
    publisher = FakePublisher()

    await service.merge_label(db_session, x.id, y.id, user.id, publish=publisher)

    y_page = await db_session.get(ReviewPage, y.id)
    await db_session.refresh(y_page)
    assert y_page is not None
    assert y_page.content_md == "# X review"  # Y inherits X's page content
    assert y_page.needs_full_rebuild is True  # full rebuild on its next manual update
    revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision)
                .where(ReviewPageRevision.label_id == y.id)
                .order_by(ReviewPageRevision.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert len(revisions) == 1
    rev = revisions[0]
    assert rev.content_md == "# X review"
    assert rev.trigger == ReviewTrigger.MERGE
    assert rev.author == ReviewAuthor.USER
    assert rev.user_id == user.id
    # X's own revisions are never deleted.
    x_revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision).where(ReviewPageRevision.label_id == x.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(x_revisions) == 1 and x_revisions[0].content_md == "# X v1"
    assert x_page.content_md == "# X review"
    assert len(publisher.events) == 1
    assert isinstance(publisher.events[0], ReviewPageUpdated)
    assert publisher.events[0].label_id == y.id


async def test_merge_chained(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    a = await make_label(db_session, pool, "A")
    b = await make_label(db_session, pool, "B")
    c = await make_label(db_session, pool, "C")
    paper = await make_paper(db_session)
    await make_paper_label(db_session, paper, a, confidence=0.9)
    await service.merge_label(db_session, a.id, b.id, user.id)
    await service.merge_label(db_session, b.id, c.id, user.id)
    a_row = await db_session.get(Label, a.id)
    await db_session.refresh(a_row)
    b_row = await db_session.get(Label, b.id)
    await db_session.refresh(b_row)
    assert a_row is not None and a_row.merged_into == c.id
    assert b_row is not None and b_row.merged_into == c.id
    row = (
        await db_session.execute(
            select(PaperLabel)
            .where(PaperLabel.paper_id == paper.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.label_id == c.id
    aliases = (
        (
            await db_session.execute(
                select(LabelAlias)
                .where(LabelAlias.label_id == c.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert {a.alias for a in aliases} == {"A", "B"}


async def test_merge_errors(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    other_pool = await make_pool(db_session, name="Other")
    x = await make_label(db_session, pool, "X")
    y = await make_label(db_session, pool, "Y")
    foreign = await make_label(db_session, other_pool, "F")
    merged = await make_label(db_session, pool, "M")
    merged.merged_into = y.id
    await db_session.flush()
    await db_session.refresh(merged)

    with pytest.raises(LabelsError) as exc:
        await service.merge_label(db_session, x.id, x.id, user.id)
    assert exc.value.status_code == 422
    with pytest.raises(LabelsError) as exc:
        await service.merge_label(db_session, x.id, UUID(int=1), user.id)
    assert exc.value.status_code == 404
    with pytest.raises(LabelsError) as exc:
        await service.merge_label(db_session, x.id, foreign.id, user.id)
    assert exc.value.status_code == 409  # different pools
    with pytest.raises(LabelsError) as exc:
        await service.merge_label(db_session, x.id, merged.id, user.id)
    assert exc.value.status_code == 404  # target is itself merged
    with pytest.raises(LabelsError) as exc:
        await service.merge_label(db_session, merged.id, y.id, user.id)
    assert exc.value.status_code == 409  # source is already merged


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


async def test_add_paper_label_existing_and_conflict(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "L")
    paper = await make_paper(db_session)
    out = await service.add_paper_label(
        db_session, paper.id, PaperLabelAddRequest(label_id=label.id), user.id
    )
    assert out.source == PaperLabelSource.HUMAN and out.rejected is False
    assert out.confidence is None and out.basis is None
    row = (
        await db_session.execute(
            select(PaperLabel).where(
                PaperLabel.paper_id == paper.id, PaperLabel.label_id == label.id
            )
        )
    ).scalar_one()
    assert row.source == PaperLabelSource.HUMAN and row.rejected is False
    with pytest.raises(LabelsError) as exc:
        await service.add_paper_label(
            db_session, paper.id, PaperLabelAddRequest(label_id=label.id), user.id
        )
    assert exc.value.status_code == 409
    with pytest.raises(LabelsError) as exc:
        await service.add_paper_label(
            db_session, UUID(int=8), PaperLabelAddRequest(label_id=label.id), user.id
        )
    assert exc.value.status_code == 404
    with pytest.raises(LabelsError) as exc:
        await service.add_paper_label(
            db_session, paper.id, PaperLabelAddRequest(label_id=UUID(int=9)), user.id
        )
    assert exc.value.status_code == 404


async def test_add_paper_label_creates_label_and_flips_rejected_row(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    paper = await make_paper(db_session)
    publisher = FakePublisher()
    out = await service.add_paper_label(
        db_session,
        paper.id,
        PaperLabelAddRequest(pool_id=pool.id, name="New", description="d"),
        user.id,
        publish=publisher,
    )
    assert out.name == "New" and out.pool_id == pool.id
    assert any(isinstance(e, LabelCreated) for e in publisher.events)

    # A rejected human row (with the LLM suggestion kept) is flipped back to non-rejected.
    created_label = await db_session.get(Label, out.label_id)
    assert created_label is not None
    await make_paper_label(db_session, paper, created_label, confidence=0.6)
    await service.remove_paper_label(db_session, paper.id, out.label_id)
    out2 = await service.add_paper_label(
        db_session, paper.id, PaperLabelAddRequest(label_id=out.label_id), user.id
    )
    assert out2.rejected is False
    rows = (
        (
            await db_session.execute(
                select(PaperLabel)
                .where(PaperLabel.paper_id == paper.id, PaperLabel.label_id == out.label_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2  # llm suggestion kept + human row flipped
    assert all(r.rejected is False for r in rows)


async def test_add_paper_label_create_conflicts(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    await make_label(db_session, pool, "Taken")
    paper = await make_paper(db_session)
    with pytest.raises(LabelsError) as exc:
        await service.add_paper_label(
            db_session,
            paper.id,
            PaperLabelAddRequest(pool_id=pool.id, name="taken"),
            user.id,
        )
    assert exc.value.status_code == 409
    with pytest.raises(LabelsError) as exc:
        await service.add_paper_label(
            db_session,
            paper.id,
            PaperLabelAddRequest(pool_id=UUID(int=6), name="x"),
            user.id,
        )
    assert exc.value.status_code == 404


async def test_remove_paper_label_semantics(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "L")
    p1 = await make_paper(db_session, title="p1")
    p2 = await make_paper(db_session, title="p2")
    p3 = await make_paper(db_session, title="p3")
    # p1: human non-rejected only -> row deleted.
    await make_paper_label(db_session, p1, label, source=PaperLabelSource.HUMAN)
    # p2: llm row + human non-rejected -> human row becomes rejected, llm row kept.
    await make_paper_label(db_session, p2, label, confidence=0.9, rationale="why")
    await make_paper_label(db_session, p2, label, source=PaperLabelSource.HUMAN)
    # p3: llm row only -> a rejected human row is created.
    await make_paper_label(db_session, p3, label, confidence=0.7)

    await service.remove_paper_label(db_session, p1.id, label.id)
    await service.remove_paper_label(db_session, p2.id, label.id)
    await service.remove_paper_label(db_session, p3.id, label.id)

    rows = {
        r.paper_id: r
        for r in (
            await db_session.execute(select(PaperLabel).execution_options(populate_existing=True))
        )
        .scalars()
        .all()
    }
    assert p1.id not in rows
    p2_rows = (
        (
            await db_session.execute(
                select(PaperLabel)
                .where(PaperLabel.paper_id == p2.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert {(r.source, r.rejected) for r in p2_rows} == {
        (PaperLabelSource.LLM, False),
        (PaperLabelSource.HUMAN, True),
    }
    p3_rows = (
        (
            await db_session.execute(
                select(PaperLabel)
                .where(PaperLabel.paper_id == p3.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert {(r.source, r.rejected) for r in p3_rows} == {
        (PaperLabelSource.LLM, False),
        (PaperLabelSource.HUMAN, True),
    }
    with pytest.raises(LabelsError) as exc:
        await service.remove_paper_label(db_session, UUID(int=4), label.id)
    assert exc.value.status_code == 404
    with pytest.raises(LabelsError) as exc:
        await service.remove_paper_label(db_session, p1.id, UUID(int=4))
    assert exc.value.status_code == 404


async def test_paper_label_pools_out_grouping_and_removed_with_suggestion(
    db_session: AsyncSession,
) -> None:
    pool_a = await make_pool(db_session, name="A pool")
    pool_b = await make_pool(db_session, name="B pool")
    la = await make_label(db_session, pool_a, "la")
    lb = await make_label(db_session, pool_b, "lb")
    lc = await make_label(db_session, pool_a, "lc")
    paper = await make_paper(db_session)
    await make_paper_label(
        db_session,
        paper,
        la,
        confidence=0.9,
        rationale="r",
        prompt_version="label_paper@v1|basis=abstract",
    )
    await make_paper_label(db_session, paper, lb, source=PaperLabelSource.HUMAN)
    # lc: llm suggestion + human removal
    await make_paper_label(db_session, paper, lc, confidence=0.5, rationale="sug")
    await make_paper_label(db_session, paper, lc, source=PaperLabelSource.HUMAN, rejected=True)

    groups = await service.paper_label_pools_out(db_session, paper.id)
    assert [g.pool_name for g in groups] == ["A pool", "B pool"]
    a_labels = {lab.name: lab for lab in groups[0].labels}
    assert a_labels["la"].source == PaperLabelSource.LLM
    assert a_labels["la"].confidence == 0.9
    assert a_labels["la"].basis == ClassificationBasis.ABSTRACT
    assert a_labels["la"].rejected is False
    removed = a_labels["lc"]
    assert removed.rejected is True
    assert removed.source == PaperLabelSource.LLM  # the stored suggestion
    assert removed.confidence == 0.5 and removed.rationale == "sug"
    b_labels = groups[1].labels
    assert b_labels[0].source == PaperLabelSource.HUMAN
    assert b_labels[0].rejected is False and b_labels[0].confidence is None


# ------------------------------------------------------------- library filters and chips
# ---------------------------------------------------------------------------


async def test_papers_label_filter_includes_merged_labels_and_skips_rejected(
    db_session: AsyncSession,
) -> None:
    pool = await make_pool(db_session)
    target = await make_label(db_session, pool, "Target")
    merged = await make_label(db_session, pool, "Merged")
    merged.merged_into = target.id
    other = await make_label(db_session, pool, "Other")
    p_direct = await make_paper(db_session, title="direct")
    p_merged = await make_paper(db_session, title="via merged")
    p_rejected = await make_paper(db_session, title="rejected")
    p_other = await make_paper(db_session, title="other")
    await make_paper_label(db_session, p_direct, target)
    await make_paper_label(db_session, p_merged, merged)
    await make_paper_label(db_session, p_rejected, target)
    await make_paper_label(
        db_session, p_rejected, target, source=PaperLabelSource.HUMAN, rejected=True
    )
    await make_paper_label(db_session, p_other, other)
    await db_session.flush()
    await db_session.refresh(merged)  # the UPDATE expired it

    ids = await _paper_ids(db_session, service.papers_label_filter(target.id))
    assert ids == {p_direct.id, p_merged.id}
    # the merged label itself also matches (its own papers)
    ids = await _paper_ids(db_session, service.papers_label_filter(merged.id))
    assert ids == {p_merged.id}


async def test_papers_pool_filter(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session, name="P1")
    other = await make_pool(db_session, name="P2")
    la = await make_label(db_session, pool, "la")
    lb = await make_label(db_session, other, "lb")
    p1 = await make_paper(db_session, title="p1")
    p2 = await make_paper(db_session, title="p2")
    await make_paper_label(db_session, p1, la)
    await make_paper_label(db_session, p2, lb)
    await db_session.flush()
    ids = await _paper_ids(db_session, service.papers_pool_filter(pool.id))
    assert ids == {p1.id}


async def test_papers_type_filter_human_override_wins(db_session: AsyncSession) -> None:
    method = await make_paper_type(db_session, "mtype")
    review = await make_paper_type(db_session, "rtype")
    p_llm = await make_paper(db_session, title="llm")
    p_override = await make_paper(db_session, title="override")
    p_none = await make_paper(db_session, title="none")
    await make_classification(db_session, p_llm, method)
    await make_classification(db_session, p_override, method)
    await make_classification(db_session, p_override, review, source=ClassificationSource.HUMAN)
    await db_session.flush()
    assert await _paper_ids(db_session, service.papers_type_filter("mtype")) == {p_llm.id}
    assert await _paper_ids(db_session, service.papers_type_filter("rtype")) == {p_override.id}
    assert await _paper_ids(db_session, service.papers_type_filter("ntype")) == set()
    assert p_none.id not in await _paper_ids(db_session, service.papers_type_filter("mtype"))


async def test_attach_label_chips_one_query_effective_only(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    la = await make_label(db_session, pool, "la")
    lb = await make_label(db_session, pool, "lb")
    p1 = await make_paper(db_session, title="p1")
    p2 = await make_paper(db_session, title="p2")
    await make_paper_label(db_session, p1, la)
    await make_paper_label(db_session, p1, lb, source=PaperLabelSource.HUMAN)
    await make_paper_label(db_session, p2, la)
    await make_paper_label(db_session, p2, lb)
    await make_paper_label(db_session, p2, lb, source=PaperLabelSource.HUMAN, rejected=True)
    await db_session.flush()
    items = await service.attach_label_chips(db_session, [_item(p1), _item(p2)])
    chips1 = {c.name for c in items[0].labels}
    chips2 = {c.name for c in items[1].labels}
    assert chips1 == {"la", "lb"}
    assert chips2 == {"la"}  # rejected human row hides the llm one
    assert all(c.pool_id == pool.id for c in items[0].labels)


# --------------------------------------------------------------------------- backfill
# ---------------------------------------------------------------------------


async def test_backfill_eligible_papers(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    current_version = await current_label_prompt_version(db_session)

    parsed = await make_paper(db_session, title="parsed")  # pdf FOUND
    needs_pdf_ok = await make_paper(
        db_session,
        title="parked ok",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="x" * 150,
    )
    needs_pdf_short = await make_paper(
        db_session,
        title="parked short",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="short",
    )
    needs_pdf_none = await make_paper(
        db_session,
        title="parked none",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract=None,
    )
    queued_fresh = await make_paper(
        db_session, title="fresh", status=PaperStatus.QUEUED, pdf_status=PdfStatus.UNKNOWN
    )
    # current labelling -> excluded
    current = await make_paper(db_session, title="current")
    await make_labelling(
        db_session, current, pool, pool_version=pool.version, prompt_version=current_version
    )
    # stale -> included
    stale_paper = await make_paper(db_session, title="stale")
    await make_labelling(db_session, stale_paper, pool, stale=True, prompt_version=current_version)
    # older pool version -> included
    old_pool = await make_paper(db_session, title="old pool version")
    await make_labelling(
        db_session, old_pool, pool, pool_version=pool.version - 1, prompt_version=current_version
    )
    # older prompt version -> included
    old_prompt = await make_paper(db_session, title="old prompt")
    await make_labelling(db_session, old_prompt, pool, prompt_version="label_paper@v0")
    # needs_pdf with current abstract-basis labelling -> excluded
    parked_current = await make_paper(
        db_session,
        title="parked current",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="y" * 150,
    )
    await make_labelling(
        db_session,
        parked_current,
        pool,
        prompt_version=f"{current_version}|basis=abstract",
    )
    # needs_pdf with a full-text-basis labelling -> included (basis mismatch)
    parked_wrong_basis = await make_paper(
        db_session,
        title="parked wrong basis",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="z" * 150,
    )
    await make_labelling(db_session, parked_wrong_basis, pool, prompt_version=current_version)
    # queued item -> skipped; parked item -> kept (reused by the enqueuer)
    busy = await make_paper(db_session, title="busy")
    db_session.add(
        QueueItem(
            paper_id=busy.id,
            kind=QueueItemKind.PROCESS,
            state=QueueItemState.QUEUED,
            priority=0,
            depth=0,
        )
    )
    parked = await make_paper(
        db_session,
        title="parked item",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="w" * 150,
    )
    parked_item = QueueItem(
        paper_id=parked.id,
        kind=QueueItemKind.PROCESS,
        state=QueueItemState.PARKED,
        priority=0,
        depth=0,
    )
    db_session.add(parked_item)
    await db_session.flush()

    papers = await service.backfill_pool_papers(db_session, pool)
    ids = {p.id for p in papers}
    assert ids == {
        parsed.id,
        needs_pdf_ok.id,
        stale_paper.id,
        old_pool.id,
        old_prompt.id,
        parked_wrong_basis.id,
        parked.id,
    }
    assert queued_fresh.id not in ids
    assert needs_pdf_short.id not in ids
    assert needs_pdf_none.id not in ids
    assert current.id not in ids
    assert parked_current.id not in ids
    assert busy.id not in ids


async def test_estimate_label_backfill_uses_label_paper_then_classify_type(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(db_session)
    db_session.add(
        LlmUsage(
            task=LlmTask.LABEL_PAPER,
            model="mistral-large-4",
            input_tokens=100,
            output_tokens=50,
            cost_usd=Decimal("0.01"),
            paper_id=paper.id,
        )
    )
    db_session.add(
        LlmUsage(
            task=LlmTask.LABEL_PAPER,
            model="mistral-large-4",
            input_tokens=100,
            output_tokens=50,
            cost_usd=Decimal("0.03"),
            paper_id=paper.id,
        )
    )
    await db_session.flush()
    cost, basis = await service.estimate_label_backfill(db_session, 4)
    assert cost == pytest.approx(4 * 0.02)
    assert "label_paper" in basis and "n=2" in basis

    # No label_paper rows: fall back to classify_type (similar size).
    await db_session.execute(delete(LlmUsage).where(LlmUsage.task == LlmTask.LABEL_PAPER))
    db_session.add(
        LlmUsage(
            task=LlmTask.CLASSIFY_TYPE,
            model="mistral-large-4",
            input_tokens=100,
            output_tokens=50,
            cost_usd=Decimal("0.10"),
            paper_id=paper.id,
        )
    )
    await db_session.flush()
    cost, basis = await service.estimate_label_backfill(db_session, 3)
    assert cost == pytest.approx(0.30)
    assert "classify_type" in basis

    # No data at all: cost cannot be estimated.
    await db_session.execute(delete(LlmUsage).where(LlmUsage.task == LlmTask.CLASSIFY_TYPE))
    await db_session.flush()
    cost, basis = await service.estimate_label_backfill(db_session, 5)
    assert cost is None
    assert "not estimated" in basis


async def test_enqueue_label_backfill_restricts_to_label_substep_and_reuses_parked(
    db_session: AsyncSession,
) -> None:
    user = await make_user(db_session)
    await make_pool(db_session)
    paper = await make_paper(db_session, title="p")
    parked = await make_paper(
        db_session,
        title="parked",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="a" * 150,
    )
    parked_item = QueueItem(
        paper_id=parked.id,
        kind=QueueItemKind.PROCESS,
        state=QueueItemState.PARKED,
        priority=0,
        depth=0,
    )
    db_session.add(parked_item)
    await db_session.flush()

    enqueued = await service.enqueue_label_backfill(
        db_session, [paper, parked], enqueued_by=user.id
    )
    assert enqueued == 2
    # populate_existing: the enqueuer's raw SQL reused the parked row, so the session's
    # identity-map copy of it is stale.
    items = {
        r.paper_id: r
        for r in (
            await db_session.execute(select(QueueItem).execution_options(populate_existing=True))
        )
        .scalars()
        .all()
    }
    for p in (paper, parked):
        item = items[p.id]
        assert item.kind == QueueItemKind.REPROCESS
        assert item.priority == Priority.MANUAL_REPROCESS
        assert item.steps == [StepName.ANALYZE]
        assert item.start_step == StepName.ANALYZE
        assert item.analysis_substeps == [AnalysisSubstepName.LABEL]
    # the parked item was reused (same row), reactivated to queued
    assert items[parked.id].id == parked_item.id
    assert items[parked.id].state == QueueItemState.QUEUED


async def test_label_pool_papers_404_and_archived_409(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    await make_pool(db_session)
    archived = await make_pool(db_session, name="Old")
    await service.archive_pool(db_session, archived.id)
    with pytest.raises(LabelsError) as exc:
        await service.label_pool_papers(
            db_session, UUID(int=11), estimate_only=True, user_id=user.id
        )
    assert exc.value.status_code == 404
    with pytest.raises(LabelsError) as exc:
        await service.label_pool_papers(
            db_session, archived.id, estimate_only=True, user_id=user.id
        )
    assert exc.value.status_code == 409


async def test_label_pool_papers_estimate_matches_enqueued(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    await make_paper(db_session, title="p1")
    await make_paper(db_session, title="p2")
    estimate = await service.label_pool_papers(
        db_session, pool.id, estimate_only=True, user_id=user.id
    )
    assert estimate.papers == 2
    assert estimate.estimated_calls == 2
    assert estimate.enqueued is None
    run = await service.label_pool_papers(db_session, pool.id, estimate_only=False, user_id=user.id)
    assert run.papers == 2
    assert run.enqueued == 2  # the estimate matches what is enqueued
    items = (await db_session.execute(select(QueueItem))).scalars().all()
    assert len(items) == 2
    assert all(i.analysis_substeps == [AnalysisSubstepName.LABEL] for i in items)
