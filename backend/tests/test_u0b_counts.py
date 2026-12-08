"""Sprint 5 U0b: ``GET /papers/counts`` (``paperz.api.papers.get_library_counts`` and
:mod:`paperz.library.counts.library_counts`).

Covers: auth (same as ``GET /papers``), the route order (declared before
``/papers/{paper_id}``, so "counts" is not parsed as a UUID), the preset counts and the
per-effective-label counts on a seeded fixture (human adds, a human rejection, a merged
label counted on its target, a non-library paper excluded), the query count (a handful of
queries, no per-label loop) and a timing assertion on a seeded dataset of a few hundred
papers.
"""

import time
from collections.abc import Iterator
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.pipeline import StepName
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Paper
from paperz.models.queue import StepTiming
from paperz.schemas.papers import LibraryCounts
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")


async def _paper(
    db: AsyncSession,
    title: str,
    *,
    is_seed: bool = False,
    status: PaperStatus = PaperStatus.READY,
    resolved: bool = True,
) -> Paper:
    """A paper; ``resolved`` adds the ``step_timings`` row the runner writes on every resolve
    commit (the R4 library predicate's signal). A QUEUED paper without it is an unexplored
    reference stub — not in the library."""
    paper = Paper(
        title=title, status=status, pdf_status=PdfStatus.FOUND, is_seed=is_seed, min_depth=0
    )
    db.add(paper)
    await db.flush()
    if resolved:
        db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
        await db.flush()
    return paper


async def _label(
    db: AsyncSession, pool: LabelPool, name: str, *, merged_into: UUID | None = None
) -> Label:
    label = Label(
        pool_id=pool.id,
        name=name,
        description=name,
        created_by=LabelCreatedBy.LLM,
        merged_into=merged_into,
    )
    db.add(label)
    await db.flush()
    return label


async def _assign(
    db: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
) -> None:
    db.add(
        PaperLabel(
            paper_id=paper.id,
            label_id=label.id,
            source=source,
            rejected=rejected,
            confidence=0.9 if source is PaperLabelSource.LLM else None,
        )
    )
    await db.flush()


@pytest.fixture
def select_counter(api_app: FastAPI) -> Iterator[dict[str, int]]:
    """Counts the SELECT statements executed on the app's engine while the fixture is active
    (the ``db`` fixture's session shares that engine, so register it only around the request
    under test)."""
    counter = {"selects": 0}
    sync_engine = api_app.state.engine.sync_engine

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        if statement.lstrip().upper().startswith("SELECT"):
            counter["selects"] += 1

    event.listen(sync_engine, "before_cursor_execute", before_cursor_execute)
    yield counter
    event.remove(sync_engine, "before_cursor_execute", before_cursor_execute)


# --------------------------------------------------------------------------- auth + route order
# ---------------------------------------------------------------------------


async def test_counts_requires_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/papers/counts")).status_code == 401


async def test_counts_route_is_not_shadowed_by_paper_id(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The route is declared before ``/papers/{paper_id}``: "counts" must not be parsed as a
    UUID (which would 422), and an unknown paper id still 404s."""
    await _paper(db, "one")
    response = await client.get("/api/v1/papers/counts")
    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())
    assert counts.all == 1
    assert (await client.get(f"/api/v1/papers/{UNKNOWN}")).status_code == 404


# ------------------------------------------------------------- the counts on a seeded fixture
# ---------------------------------------------------------------------------


async def test_counts_presets_and_effective_labels(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, select_counter: dict[str, int]
) -> None:
    pool = LabelPool(name="Topics", description="pool")
    db.add(pool)
    await db.flush()
    label_a = await _label(db, pool, "alpha")
    label_b = await _label(db, pool, "beta", merged_into=label_a.id)  # merged into alpha
    label_c = await _label(db, pool, "gamma")
    await _label(db, pool, "delta")  # no papers at all: must not appear in labels

    seed = await _paper(db, "seed", is_seed=True)
    await _paper(db, "seed needs pdf", is_seed=True, status=PaperStatus.NEEDS_PDF)
    explored_llm = await _paper(db, "explored llm")
    explored_merged = await _paper(db, "explored merged")
    explored_rejected = await _paper(db, "explored rejected")
    explored_human = await _paper(db, "explored human")
    stub = await _paper(db, "unexplored stub", status=PaperStatus.QUEUED, resolved=False)

    await _assign(db, explored_llm, label_a)
    await _assign(db, explored_merged, label_b)  # counts under alpha (merge target)
    await _assign(db, explored_rejected, label_a)  # llm row ...
    await _assign(db, explored_rejected, label_a, source=PaperLabelSource.HUMAN, rejected=True)
    await _assign(db, explored_human, label_a, source=PaperLabelSource.HUMAN)
    await _assign(db, stub, label_a)  # not a library paper: must not count
    await _assign(db, seed, label_c)

    select_counter["selects"] = 0
    response = await client.get("/api/v1/papers/counts")
    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())

    # 6 library papers (the queued stub without a resolve timing is excluded).
    assert counts.all == 6
    assert counts.seeds == 2
    assert counts.explored == 4
    assert counts.needs_pdf == 1
    # Effective labels of library papers: alpha via the llm row, the merged beta row and the
    # human row = 3; the rejected pair and the stub's row do not count; gamma has the seed.
    assert counts.labels == {label_a.id: 3, label_c.id: 1}
    # A handful of queries in total, no per-label loop (2 expected: the presets aggregation
    # and the grouped label counts).
    assert select_counter["selects"] <= 3


async def test_counts_empty_library(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.get("/api/v1/papers/counts")
    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())
    assert counts == LibraryCounts(all=0, seeds=0, explored=0, needs_pdf=0, labels={})


# ------------------------------------------------------- timing on a few hundred papers
# ---------------------------------------------------------------------------


async def test_counts_fast_on_a_few_hundred_papers(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, select_counter: dict[str, int]
) -> None:
    """A seeded dataset of 300 papers (30 of them unexplored stubs), 20 labels on the library
    papers: the endpoint answers in well under a second and with a handful of queries — the
    live size (10k papers, 450 in the library, 111 labels) stays cheap because nothing loops
    per label or per paper."""
    papers = [
        Paper(
            title=f"paper {i}",
            status=(
                PaperStatus.QUEUED
                if i % 10 == 0
                else (PaperStatus.NEEDS_PDF if i % 7 == 0 else PaperStatus.READY)
            ),
            pdf_status=PdfStatus.FOUND,
            is_seed=(i % 5 == 0),
            min_depth=0,
        )
        for i in range(300)
    ]
    db.add_all(papers)
    await db.flush()
    db.add_all(
        StepTiming(paper_id=p.id, step=StepName.RESOLVE, duration_ms=1)
        for p in papers
        if p.status != PaperStatus.QUEUED
    )
    pool = LabelPool(name="bulk", description="bulk pool")
    db.add(pool)
    await db.flush()
    labels = [
        Label(pool_id=pool.id, name=f"label {k}", description="d", created_by=LabelCreatedBy.LLM)
        for k in range(20)
    ]
    db.add_all(labels)
    await db.flush()
    db.add_all(
        PaperLabel(paper_id=papers[i].id, label_id=labels[i % 20].id, source=PaperLabelSource.LLM)
        for i in range(300)
        if papers[i].status != PaperStatus.QUEUED
    )
    await db.flush()

    in_library = [p for p in papers if p.status != PaperStatus.QUEUED]
    expected_labels = {labels[k].id: 15 for k in range(20) if k % 10 != 0}

    select_counter["selects"] = 0
    start = time.perf_counter()
    response = await client.get("/api/v1/papers/counts")
    elapsed = time.perf_counter() - start

    assert response.status_code == 200
    counts = LibraryCounts.model_validate(response.json())
    assert counts.all == len(in_library) == 270
    assert counts.seeds == sum(1 for p in in_library if p.is_seed)
    assert counts.explored == sum(1 for p in in_library if not p.is_seed)
    assert counts.needs_pdf == sum(1 for p in in_library if p.status is PaperStatus.NEEDS_PDF)
    assert counts.labels == expected_labels
    assert select_counter["selects"] <= 3
    assert elapsed < 1.0, f"GET /papers/counts took {elapsed:.3f}s on 300 seeded papers"
