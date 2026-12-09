"""Seeds-first library: "Make seed" and the seed counts.

Covers ``POST /papers/{id}/seed`` (:func:`paperz.api.papers.seed_paper`, sharing
``_make_seed`` with ``POST /papers``): an explored paper becomes a seed at depth 0 with an
exploration run and a ``process`` item at ``Priority.USER_ADDED``; idempotence (no second run,
no second open item); an active run is reused; ``added_by`` is only filled when NULL; 401/404.
Then ``ReferenceCounts.unprocessed`` (the explore step's full-``process`` rule) and
``LibraryCounts.label_seeds`` (seeds per effective label, same grouped query as ``labels``).
"""

import uuid
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    UserRole,
)
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.pipeline import Priority, StepName
from paperz.library.counts import paper_reference_counts
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Citation, Paper
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.models.users import User
from paperz.queue.service import OPEN_STATES
from paperz.schemas.papers import LibraryCounts, SeedPaperResponse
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
    is_seed: bool = False,
    min_depth: int = 1,
    resolved: bool = True,
    added_by: UUID | None = None,
) -> Paper:
    """A paper; ``resolved`` adds the resolve timing that puts it in the library."""
    paper = Paper(
        title=title,
        status=status,
        pdf_status=PdfStatus.FOUND,
        is_seed=is_seed,
        min_depth=min_depth,
        added_by=added_by,
    )
    db.add(paper)
    await db.flush()
    if resolved:
        db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
        await db.flush()
    return paper


async def _cite(
    db: AsyncSession, citing: Paper, cited: Paper | None, raw: str | None = None
) -> None:
    cited_id = cited.id if cited is not None else None
    db.add(Citation(citing_id=citing.id, cited_id=cited_id, raw_reference=raw))
    await db.flush()


async def _explored_with_references(db: AsyncSession) -> Paper:
    """An explored, processed paper whose references cover every case of the explore rule:
    an unexplored stub and a paper still in the pipeline (both enqueued as a full process), a
    ready paper (never re-processed), a ``needs_pdf`` and a ``failed`` paper (never
    auto-enqueued), a self-citation and an unresolved reference (no paper)."""
    paper = await _paper(db, "explored paper")
    await _cite(db, paper, await _paper(db, "stub", status=PaperStatus.QUEUED, resolved=False))
    await _cite(db, paper, await _paper(db, "in the pipeline", status=PaperStatus.PARSING))
    await _cite(db, paper, await _paper(db, "ready"))
    await _cite(db, paper, await _paper(db, "parked", status=PaperStatus.NEEDS_PDF))
    await _cite(db, paper, await _paper(db, "failed", status=PaperStatus.FAILED))
    await _cite(db, paper, paper)
    await _cite(db, paper, None, raw="Doe, J. 2020. Some unresolved reference.")
    return paper


async def _runs(db: AsyncSession, paper: Paper) -> list[ExplorationRun]:
    return list(
        (await db.execute(select(ExplorationRun).where(ExplorationRun.seed_paper_id == paper.id)))
        .scalars()
        .all()
    )


async def _open_items(db: AsyncSession, paper: Paper) -> list[QueueItem]:
    return list(
        (
            await db.execute(
                select(QueueItem).where(
                    QueueItem.paper_id == paper.id, QueueItem.state.in_(OPEN_STATES)
                )
            )
        )
        .scalars()
        .all()
    )


# --------------------------------------------------------------- POST /papers/{id}/seed
# ---------------------------------------------------------------------------


async def test_seed_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.post(f"/api/v1/papers/{UNKNOWN}/seed")).status_code == 401


async def test_seed_unknown_paper_404(client: httpx.AsyncClient, authed: None) -> None:
    response = await client.post(f"/api/v1/papers/{UNKNOWN}/seed")
    assert response.status_code == 404
    assert response.json()["detail"] == "paper not found"


async def test_seed_makes_an_explored_paper_a_seed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _explored_with_references(db)

    response = await client.post(f"/api/v1/papers/{paper.id}/seed")
    assert response.status_code == 200
    body = SeedPaperResponse.model_validate(response.json())
    assert body.paper.id == paper.id
    assert body.paper.is_seed is True
    assert body.paper.min_depth == 0
    assert body.paper.added_by == TEST_USER.id
    assert body.paper.queue is not None
    assert body.paper.queue.kind == QueueItemKind.PROCESS
    assert body.paper.queue.state == QueueItemState.QUEUED
    assert body.paper.queue.priority == Priority.USER_ADDED
    assert body.paper.queue.depth == 0
    # The stub and the paper still in the pipeline: the ready, parked and failed references,
    # the self-citation and the unresolved reference are not processed again.
    assert body.references_queued == 2
    assert body.paper.reference_counts.unprocessed == 2

    runs = await _runs(db, paper)
    assert len(runs) == 1
    assert runs[0].state == ExplorationRunState.ACTIVE
    assert runs[0].max_depth == 1  # the seeded exploration.max_depth
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].kind == QueueItemKind.PROCESS
    assert items[0].exploration_run_id == runs[0].id
    assert items[0].enqueued_by == TEST_USER.id


async def test_seed_is_idempotent(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "explored")
    first = await client.post(f"/api/v1/papers/{paper.id}/seed")
    second = await client.post(f"/api/v1/papers/{paper.id}/seed")
    assert first.status_code == second.status_code == 200
    assert SeedPaperResponse.model_validate(second.json()).paper.is_seed is True
    runs = await _runs(db, paper)
    assert len(runs) == 1
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].exploration_run_id == runs[0].id


async def test_seed_reuses_the_active_run_and_keeps_added_by(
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
    paper = await _paper(db, "a seed already", is_seed=True, min_depth=0, added_by=other.id)
    run = ExplorationRun(seed_paper_id=paper.id, max_depth=1)
    db.add(run)
    await db.flush()

    response = await client.post(f"/api/v1/papers/{paper.id}/seed")
    assert response.status_code == 200
    body = SeedPaperResponse.model_validate(response.json())
    assert body.paper.added_by == other.id  # only filled when NULL
    assert [r.id for r in await _runs(db, paper)] == [run.id]
    items = await _open_items(db, paper)
    assert len(items) == 1
    assert items[0].exploration_run_id == run.id


async def test_seed_creates_a_run_when_the_previous_one_is_done(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, "explored", min_depth=1)
    finished = ExplorationRun(
        seed_paper_id=paper.id, max_depth=1, state=ExplorationRunState.CANCELLED
    )
    db.add(finished)
    await db.flush()

    assert (await client.post(f"/api/v1/papers/{paper.id}/seed")).status_code == 200
    runs = await _runs(db, paper)
    assert len(runs) == 2
    active = [r for r in runs if r.state == ExplorationRunState.ACTIVE]
    assert len(active) == 1 and active[0].id != finished.id
    assert (await _open_items(db, paper))[0].exploration_run_id == active[0].id


# ------------------------------------------------------------ ReferenceCounts.unprocessed
# ---------------------------------------------------------------------------


async def test_reference_counts_unprocessed_follows_the_explore_rule(db: AsyncSession) -> None:
    paper = await _explored_with_references(db)
    counts = await paper_reference_counts(db, paper.id)
    assert counts.total == 7
    assert counts.linked == 6
    assert counts.unresolved == 1
    assert counts.unprocessed == 2


async def test_reference_counts_unprocessed_zero_without_references(db: AsyncSession) -> None:
    paper = await _paper(db, "alone")
    assert (await paper_reference_counts(db, paper.id)).unprocessed == 0


# ------------------------------------------------------------ LibraryCounts.label_seeds
# ---------------------------------------------------------------------------


async def test_counts_label_seeds(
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

    seed = await _paper(db, "seed", is_seed=True, min_depth=0)
    seed_merged = await _paper(db, "seed via merged label", is_seed=True, min_depth=0)
    seed_rejected = await _paper(db, "seed rejected", is_seed=True, min_depth=0)
    explored = await _paper(db, "explored")
    stub_seed = await _paper(
        db, "seed not resolved yet", status=PaperStatus.QUEUED, is_seed=True, resolved=False
    )

    def assign(paper: Paper, target: Label, **kwargs: object) -> PaperLabel:
        return PaperLabel(paper_id=paper.id, label_id=target.id, **kwargs)

    db.add_all(
        [
            assign(seed, alpha, source=PaperLabelSource.LLM, confidence=0.9),
            assign(seed_merged, beta, source=PaperLabelSource.LLM, confidence=0.9),
            assign(seed_rejected, alpha, source=PaperLabelSource.LLM, confidence=0.9),
            assign(seed_rejected, alpha, source=PaperLabelSource.HUMAN, rejected=True),
            assign(explored, alpha, source=PaperLabelSource.HUMAN),
            assign(explored, gamma, source=PaperLabelSource.LLM, confidence=0.9),
            assign(stub_seed, gamma, source=PaperLabelSource.LLM, confidence=0.9),
        ]
    )
    await db.flush()

    select_counter["selects"] = 0
    response = await client.get("/api/v1/papers/counts")
    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())
    # alpha: the seed, the seed through the merged beta, the explored paper (the rejected
    # seed does not count); gamma: the explored paper only (the unresolved seed is not in the
    # library) — its seed count is present, at 0.
    assert counts.labels == {alpha.id: 3, gamma.id: 1}
    assert counts.label_seeds == {alpha.id: 2, gamma.id: 0}
    # Still the same two queries (presets + one grouped label query).
    assert select_counter["selects"] <= 3
