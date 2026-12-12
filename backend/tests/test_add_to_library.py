"""Library model: "Add to library" (``POST /papers/{id}/library``) and the counts.

Covers ``POST /papers/{id}/library`` (:func:`paperz.api.papers.add_to_library`, sharing
``_add_to_library`` with ``POST /papers``) for each starting status: an ``unprocessed`` reference
gets a full ``process`` item at ``Priority.USER_ADDED``; a ``ready`` paper gets one starting at
``references``; a ``needs_pdf`` paper's parked item is reactivated and its progress reset so
``pdf_search`` re-runs; a ``failed`` paper gets a fresh full item; a ``queued`` paper keeps its
single open item (priority bumped). Idempotent on a library paper (200, one open item);
``added_by`` is only filled when NULL; 401/404. Then ``ReferenceCounts.unprocessed`` (cited
papers that are not in the library) and ``LibraryCounts`` (``all`` / ``needs_pdf`` / ``labels``).
"""

import uuid
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, QueueItemState, UserRole
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.pipeline import Priority, StepName
from paperz.library.counts import paper_reference_counts
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.users import User
from paperz.queue.service import OPEN_STATES
from paperz.schemas.papers import AddToLibraryResponse, LibraryCounts
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_library_counts import select_counter as select_counter  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")


async def _paper(
    db: AsyncSession,
    title: str,
    *,
    status: PaperStatus = PaperStatus.READY,
    in_library: bool = False,
    added_by: UUID | None = None,
    last_completed_step: StepName | None = None,
) -> Paper:
    paper = Paper(
        title=title,
        status=status,
        pdf_status=PdfStatus.FOUND,
        in_library=in_library,
        added_by=added_by,
        last_completed_step=last_completed_step,
    )
    db.add(paper)
    await db.flush()
    return paper


async def _cite(
    db: AsyncSession, citing: Paper, cited: Paper | None, raw: str | None = None
) -> None:
    cited_id = cited.id if cited is not None else None
    db.add(Citation(citing_id=citing.id, cited_id=cited_id, raw_reference=raw))
    await db.flush()


async def _open_items(db: AsyncSession, paper: Paper) -> list[QueueItem]:
    return list(
        (
            await db.execute(
                select(QueueItem)
                .where(QueueItem.paper_id == paper.id, QueueItem.state.in_(OPEN_STATES))
                .execution_options(
                    populate_existing=True
                )  # the enqueuer's raw SQL bypasses the ORM cache
            )
        )
        .scalars()
        .all()
    )


# ------------------------------------------------------- POST /papers/{id}/library
# ---------------------------------------------------------------------------


async def test_add_to_library_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.post(f"/api/v1/papers/{UNKNOWN}/library")).status_code == 401


async def test_add_to_library_unknown_paper_404(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post(f"/api/v1/papers/{UNKNOWN}/library")
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_unprocessed_reference_gets_a_full_process(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "a reference", status=PaperStatus.UNPROCESSED)

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    body = AddToLibraryResponse.model_validate(response.json())
    assert body.paper.id == paper.id
    assert body.paper.in_library is True
    assert body.paper.status == PaperStatus.QUEUED
    assert body.paper.added_by == TEST_USER.id
    assert body.paper.queue is not None
    assert body.paper.queue.kind == QueueItemKind.PROCESS
    assert body.paper.queue.state == QueueItemState.QUEUED
    assert body.paper.queue.priority == Priority.USER_ADDED
    assert body.paper.queue.current_step is None

    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].kind == QueueItemKind.PROCESS
    assert items[0].priority == Priority.USER_ADDED
    assert items[0].start_step is None  # a full process: from resolve
    assert items[0].enqueued_by == TEST_USER.id
    # A fresh item resets the pipeline progress.
    stored = await db.get(Paper, paper.id)
    assert stored is not None and stored.last_completed_step is None


async def test_ready_paper_gets_a_references_only_item(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(
        db, "analysed before", status=PaperStatus.READY, last_completed_step=StepName.ANALYZE
    )

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    body = AddToLibraryResponse.model_validate(response.json())
    assert body.paper.in_library is True
    assert body.paper.status == PaperStatus.READY  # untouched until the runner starts
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].kind == QueueItemKind.PROCESS
    assert items[0].priority == Priority.USER_ADDED
    assert items[0].start_step == StepName.REFERENCES


async def test_needs_pdf_paper_reactivates_the_parked_item_and_reruns_pdf_search(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(
        db,
        "parked",
        status=PaperStatus.NEEDS_PDF,
        last_completed_step=StepName.PDF_SEARCH,
    )
    paper.pdf_status = PdfStatus.NOT_FOUND
    parked = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.USER_ADDED,
        state=QueueItemState.PARKED,
    )
    db.add(parked)
    await db.flush()

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].id == parked.id  # the parked row is reactivated, not duplicated
    assert items[0].state == QueueItemState.QUEUED
    assert items[0].priority == Priority.USER_ADDED
    # The progress reset makes the full process re-run pdf_search (not resume past it).
    stored = await db.get(Paper, paper.id)
    assert stored is not None and stored.last_completed_step is None


async def test_failed_paper_gets_a_fresh_full_process(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "failed", status=PaperStatus.FAILED)
    old = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        state=QueueItemState.FAILED,
        last_error="boom",
    )
    db.add(old)
    await db.flush()

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].id != old.id  # the failed row is terminal: a fresh item is inserted
    assert items[0].state == QueueItemState.QUEUED
    assert items[0].priority == Priority.USER_ADDED
    assert items[0].start_step is None
    stored = await db.get(Paper, paper.id)
    assert stored is not None and stored.last_completed_step is None


async def test_queued_paper_keeps_one_open_item_with_bumped_priority(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "queued", status=PaperStatus.QUEUED, in_library=True)
    item = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.PROCESS,
        priority=Priority.IMPORT,
        state=QueueItemState.QUEUED,
    )
    db.add(item)
    await db.flush()

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].id == item.id
    assert items[0].priority == Priority.USER_ADDED


async def test_add_to_library_is_idempotent_on_a_library_paper(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "already in the library", in_library=True)
    first = await client.post(f"/api/v1/papers/{paper.id}/library")
    second = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert first.status_code == second.status_code == 200
    assert AddToLibraryResponse.model_validate(second.json()).paper.in_library is True
    items = await _open_items(db, paper)
    assert len(items) == 1  # never a second open item


async def test_added_by_is_only_filled_when_null(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    other = User(
        id=uuid.uuid4(),
        email="other@example.com",
        password_hash="not-a-real-hash",
        name="Other",
        role=UserRole.MEMBER,
    )
    db.add(other)
    await db.flush()
    paper = await _paper(db, "added by someone else", in_library=True, added_by=other.id)

    response = await client.post(f"/api/v1/papers/{paper.id}/library")
    assert response.status_code == 200
    body = AddToLibraryResponse.model_validate(response.json())
    assert body.paper.added_by == other.id


# ------------------------------------------------------------ ReferenceCounts.unprocessed
# ---------------------------------------------------------------------------


async def test_reference_counts_unprocessed_counts_references_not_in_library(
    db: AsyncSession,
) -> None:
    paper = await _paper(db, "library paper", in_library=True)
    await _cite(db, paper, await _paper(db, "reference a", status=PaperStatus.UNPROCESSED))
    await _cite(db, paper, await _paper(db, "reference b", status=PaperStatus.UNPROCESSED))
    await _cite(db, paper, await _paper(db, "in library", in_library=True))
    await _cite(db, paper, paper)  # self-citation: never counted
    await _cite(db, paper, None, raw="Doe, J. 2020. Some unresolved reference.")
    counts = await paper_reference_counts(db, paper.id)
    assert counts.total == 5
    assert counts.linked == 4
    assert counts.unresolved == 1
    assert counts.in_library == 2  # the in-library reference and the self-citation
    assert counts.unprocessed == 2


async def test_reference_counts_unprocessed_zero_without_references(db: AsyncSession) -> None:
    paper = await _paper(db, "alone")
    assert (await paper_reference_counts(db, paper.id)).unprocessed == 0


# ------------------------------------------------------------------- LibraryCounts
# ---------------------------------------------------------------------------


async def test_counts_all_needs_pdf_and_labels(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, select_counter: dict[str, int]
) -> None:
    pool = LabelPool(name="Topics", description="pool")
    db.add(pool)
    await db.flush()

    def label(name: str, merged_into: UUID | None = None) -> Label:
        return Label(
            pool_id=pool.id,
            name=name,
            description=name,
            created_by=LabelCreatedBy.LLM,
            merged_into=merged_into,
        )

    alpha = label("alpha")
    gamma = label("gamma")
    db.add_all([alpha, gamma])
    await db.flush()
    beta = label("beta", merged_into=alpha.id)
    db.add(beta)
    await db.flush()

    library = await _paper(db, "library paper", in_library=True)
    library_merged = await _paper(db, "library via merged label", in_library=True)
    library_rejected = await _paper(db, "library rejected", in_library=True)
    needs_pdf = await _paper(db, "needs pdf", status=PaperStatus.NEEDS_PDF, in_library=True)
    reference = await _paper(db, "a reference")  # not in the library: not counted

    def assign(paper: Paper, target: Label, **kwargs: object) -> PaperLabel:
        return PaperLabel(paper_id=paper.id, label_id=target.id, **kwargs)

    db.add_all(
        [
            assign(library, alpha, source=PaperLabelSource.LLM, confidence=0.9),
            assign(library_merged, beta, source=PaperLabelSource.LLM, confidence=0.9),
            assign(library_rejected, alpha, source=PaperLabelSource.LLM, confidence=0.9),
            assign(library_rejected, alpha, source=PaperLabelSource.HUMAN, rejected=True),
            assign(reference, gamma, source=PaperLabelSource.HUMAN),
            assign(needs_pdf, gamma, source=PaperLabelSource.LLM, confidence=0.9),
        ]
    )
    await db.flush()

    select_counter["selects"] = 0
    response = await client.get("/api/v1/papers/counts")
    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())
    # all: the four library papers (the reference is not in the library); needs_pdf: 1;
    # labels: alpha counts the library paper and the one via merged beta (the rejected row
    # does not count), gamma only the needs_pdf paper (the reference's label is not counted).
    assert counts.all == 4
    assert counts.needs_pdf == 1
    assert counts.labels == {alpha.id: 2, gamma.id: 1}
    # Still the same two queries (presets + one grouped label query).
    assert select_counter["selects"] <= 3
