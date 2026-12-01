"""Shared fixtures and factories for the T34 (review engine) tests.

Imported by the ``test_t34_*.py`` modules. Database tests use the ``db_session`` fixture from
``conftest.py`` (one rolled-back outer transaction); ``db_sm`` binds a sessionmaker to the same
connection with ``create_savepoint`` so the engine's own short transactions
(``sessionmaker.begin()``) stay inside that outer transaction — the same pattern as
``tests/test_queue_support.py``'s ``db_sm``.

No test touches the network or a real LLM: the engine gets a
:class:`~paperz.contracts.fakes.FakeLlmClient` and an
:class:`~paperz.contracts.fakes.InMemoryPromptRepo` seeded with the shipped review templates, and
a frozen clock (no sleeping anywhere).
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from paperz.contracts.domain import ClassificationSource, LlmTask, PaperStatus
from paperz.contracts.fakes import (
    FakeLlmClient,
    InMemoryPromptRepo,
    RecordingPublisher,
)
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewBuildMode,
    ReviewTrigger,
)
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.llm.defaults.reviews import REVIEW_TEMPLATES
from paperz.models.analysis import (
    CitationClassification,
    CitationType,
    PaperClassification,
    PaperType,
    Summary,
)
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.models.reviews import ReviewBuildRun, ReviewPage
from paperz.reviews.engine import ReviewEngine
from paperz.schemas.llm_outputs_labels import (
    ReviewNotesOutput,
    ReviewRebuildOutput,
    ReviewUpdateOutput,
)

pytestmark = pytest.mark.db

#: A frozen "now" for the tests (Europe/Paris 04:00 on 2026-12-02 == 03:00 UTC).
FROZEN_NOW = datetime(2026, 12, 2, 3, 0, tzinfo=UTC)


class Clock:
    """A mutable frozen clock: tests move it forward explicitly, never by sleeping."""

    def __init__(self, now: datetime = FROZEN_NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        from datetime import timedelta

        self.now = self.now + timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
async def db_sm(db_session: AsyncSession) -> async_sessionmaker[AsyncSession]:
    """A sessionmaker on the test's connection (savepoints inside the rolled-back transaction),
    for the engine's own short transactions."""
    assert db_session.bind is not None
    return async_sessionmaker(
        bind=db_session.bind, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


def review_prompts() -> InMemoryPromptRepo:
    """The shipped version-1 review templates as an in-memory prompt repo."""
    return InMemoryPromptRepo(list(REVIEW_TEMPLATES))


def default_llm(
    content_md: str = "# Review\n\nUpdated by the librarian.",
) -> FakeLlmClient:
    """A fake LLM answering every review task with fixed outputs."""
    return FakeLlmClient(
        {
            LlmTask.REVIEW_UPDATE: ReviewUpdateOutput(
                content_md=content_md, change_summary="integrated the new papers"
            ),
            LlmTask.REVIEW_NOTES: ReviewNotesOutput(
                notes_md="# Notes\n\nSome notes.", themes=["theme one", "theme two"]
            ),
            LlmTask.REVIEW_REBUILD: ReviewRebuildOutput(
                content_md=content_md, change_summary="rebuilt from the cluster notes"
            ),
        }
    )


@pytest.fixture
def llm() -> FakeLlmClient:
    return default_llm()


@pytest.fixture
def publisher() -> RecordingPublisher:
    return RecordingPublisher()


@pytest.fixture
async def engine(
    db_sm: async_sessionmaker[AsyncSession],
    llm: FakeLlmClient,
    clock: Clock,
    publisher: RecordingPublisher,
) -> ReviewEngine:
    return ReviewEngine(db_sm, llm=llm, prompts=review_prompts(), clock=clock, publish=publisher)


class FakeDeferrer:
    """Records the review-build jobs the API would defer on the maintenance queue."""

    def __init__(self) -> None:
        self.calls: list[tuple[UUID, UUID, ReviewBuildMode]] = []

    async def defer_review_build(
        self, *, run_id: UUID, label_id: UUID, mode: ReviewBuildMode
    ) -> None:
        self.calls.append((run_id, label_id, mode))


# --------------------------------------------------------------------------- factories


async def make_user(session: AsyncSession, user_id: UUID | None = None) -> UUID:
    """A ``users`` row (for the ``updated_by_user_id`` / ``user_id`` FKs) and its id."""
    from paperz.models.users import User

    user_id = user_id or uuid4()
    session.add(
        User(
            id=user_id,
            email=f"user-{user_id}@example.com",
            password_hash="not-a-real-hash",
            name="Test User",
            role="admin",
        )
    )
    await session.flush()
    return user_id


async def make_pool(session: AsyncSession, name: str = "Topics", **kwargs: object) -> LabelPool:
    pool = LabelPool(name=name, **kwargs)
    session.add(pool)
    await session.flush()
    return pool


async def make_label(
    session: AsyncSession,
    pool: LabelPool,
    name: str,
    *,
    created_by: LabelCreatedBy = LabelCreatedBy.LLM,
    merged_into: UUID | None = None,
    description: str | None = None,
) -> Label:
    label = Label(
        pool_id=pool.id,
        name=name,
        description=description,
        created_by=created_by,
        merged_into=merged_into,
    )
    session.add(label)
    await session.flush()
    return label


async def make_paper(
    session: AsyncSession,
    citation_key: str | None,
    title: str | None = None,
    *,
    status: PaperStatus = PaperStatus.READY,
    abstract: str | None = "An abstract.",
    year: int = 2024,
    embedding: list[float] | None = None,
) -> Paper:
    paper = Paper(
        title=title or f"Paper {citation_key}",
        citation_key=citation_key,
        abstract=abstract,
        year=year,
        status=status,
        embedding=embedding,
    )
    session.add(paper)
    await session.flush()
    return paper


async def add_paper_label(
    session: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
    at: datetime | None = None,
) -> PaperLabel:
    """One ``paper_labels`` row with an explicit watermark timestamp (``labelled_at``)."""
    at = at or FROZEN_NOW
    row = PaperLabel(
        paper_id=paper.id,
        label_id=label.id,
        source=source,
        rejected=rejected,
        created_at=at,
        updated_at=at,
    )
    session.add(row)
    await session.flush()
    return row


async def paper_type_id(session: AsyncSession, key: str = "method") -> UUID:
    row = (
        await session.execute(
            select(PaperType.id).where(PaperType.key == key, PaperType.active.is_(True))
        )
    ).scalar_one()
    return row


async def citation_type_ids(session: AsyncSession, keys: tuple[str, ...]) -> dict[str, UUID]:
    rows = (
        await session.execute(
            select(CitationType.key, CitationType.id).where(CitationType.key.in_(keys))
        )
    ).all()
    return dict(rows)


async def make_summary(
    session: AsyncSession,
    paper: Paper,
    *,
    tldr: str = "A tldr.",
    contributions: tuple[str, ...] = ("A contribution.",),
    type_key: str = "method",
) -> Summary:
    summary = Summary(
        paper_id=paper.id,
        version=1,
        primary_type_id=await paper_type_id(session, type_key),
        content={"contributions": list(contributions)},
        tldr=tldr,
    )
    session.add(summary)
    await session.flush()
    return summary


async def make_classification(
    session: AsyncSession,
    paper: Paper,
    *,
    type_key: str = "method",
    source: ClassificationSource = ClassificationSource.LLM,
) -> PaperClassification:
    row = PaperClassification(
        paper_id=paper.id,
        primary_type_id=await paper_type_id(session, type_key),
        source=source,
    )
    session.add(row)
    await session.flush()
    return row


async def make_edge(
    session: AsyncSession,
    citing: Paper,
    cited: Paper,
    *,
    types: tuple[str, ...] = ("supports",),
    source: ClassificationSource = ClassificationSource.LLM,
) -> Citation:
    citation = Citation(citing_id=citing.id, cited_id=cited.id)
    session.add(citation)
    await session.flush()
    type_ids = await citation_type_ids(session, types)
    for key in types:
        session.add(
            CitationClassification(
                citation_id=citation.id,
                citation_type_id=type_ids[key],
                source=source,
            )
        )
    await session.flush()
    return citation


async def make_page(
    session: AsyncSession,
    label: Label,
    *,
    content_md: str = "",
    updated_at: datetime | None = None,
    built_through: datetime | None = None,
    needs_full_rebuild: bool = False,
    last_built_at: datetime | None = None,
    last_full_build_at: datetime | None = None,
    papers_at_full_build: int | None = None,
) -> ReviewPage:
    page = ReviewPage(
        label_id=label.id,
        content_md=content_md,
        updated_at=updated_at or FROZEN_NOW,
        built_through=built_through,
        needs_full_rebuild=needs_full_rebuild,
        last_built_at=last_built_at,
        last_full_build_at=last_full_build_at,
        papers_at_full_build=papers_at_full_build,
    )
    session.add(page)
    await session.flush()
    return page


async def make_run(
    session: AsyncSession,
    trigger: ReviewTrigger | None = None,
    *,
    started_at: datetime | None = None,
) -> ReviewBuildRun:
    run = ReviewBuildRun(
        trigger=trigger if trigger is not None else ReviewTrigger.MANUAL,
        started_at=started_at or FROZEN_NOW,
    )
    session.add(run)
    await session.flush()
    return run


# --------------------------------------------------------------------------- embeddings


def basis_vector(index: int, dim: int = EMBEDDING_DIM) -> list[float]:
    """The ``index``-th canonical basis vector (cosine 1 with itself, 0 with the others)."""
    vector = [0.0] * dim
    vector[index] = 1.0
    return vector


def mixed_vector(i: int, j: int, dim: int = EMBEDDING_DIM) -> list[float]:
    """``e_i + e_j`` (cosine 1/sqrt(2) with either basis vector, 0 with the rest)."""
    vector = [0.0] * dim
    vector[i] = 1.0
    vector[j] = 1.0
    return vector


def prompt_texts(llm: FakeLlmClient, task: LlmTask) -> list[str]:
    """The rendered user+system prompt texts of every recorded call of ``task``."""
    return [
        "\n".join(m["content"] for m in call.messages) for call in llm.calls if call.task == task
    ]
