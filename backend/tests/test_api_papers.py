"""Tests for the papers API (``paperz.api.papers``, T8b): auth, ``POST /papers`` (identifier and
publisher-URL paths, dedup, seed/exploration-run/enqueue side effects), the filtered and
cursor-paginated list, the detail endpoint, citations in both directions, and the PDF upload.

All tests run against the per-worktree Postgres inside a rolled-back transaction; the routes'
own commits release the savepoint only, so nothing leaks between tests.
"""

import hashlib
from datetime import UTC, datetime
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.pipeline import Priority, StepName
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.schemas.papers import (
    AddPaperResponse,
    CitationsResponse,
    CitationTargetKind,
    PaperDetail,
    PaperListResponse,
    PdfUploadResponse,
)
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

PDF_BYTES = (
    b"%PDF-1.4\n"
    + b"% a plausible test pdf payload, padded past the 10 KB minimum\n"
    + b"x" * 11_000
)


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(**kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def _author(db: AsyncSession, paper: Paper, name: str, position: int = 0) -> None:
    author = Author(name=name)
    db.add(author)
    await db.flush()
    db.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=position))
    await db.flush()


async def _queue_item(db: AsyncSession, paper: Paper, **kwargs: object) -> QueueItem:
    item = QueueItem(paper_id=paper.id, **kwargs)
    db.add(item)
    await db.flush()
    return item


async def _mark_resolved(db: AsyncSession, paper: Paper) -> None:
    """The resolve step completed once for this paper (a ``step_timings`` row, as the runner
    writes on every step commit) — R4: the Library lists resolved papers only."""
    db.add(StepTiming(paper_id=paper.id, step=StepName.RESOLVE, duration_ms=5))
    await db.flush()


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_papers_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/papers")).status_code == 401
    assert (await client.post("/api/v1/papers", json={"identifier": "10.1/x"})).status_code == 401
    assert (await client.get(f"/api/v1/papers/{UNKNOWN}")).status_code == 401
    assert (await client.get(f"/api/v1/papers/{UNKNOWN}/citations")).status_code == 401
    assert (
        await client.post(
            f"/api/v1/papers/{UNKNOWN}/pdf",
            files={"file": ("p.pdf", PDF_BYTES, "application/pdf")},
        )
    ).status_code == 401


# --------------------------------------------------------------------------- POST /papers
# ---------------------------------------------------------------------------


async def test_add_paper_by_doi_creates_seed_run_and_queue_item(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.post("/api/v1/papers", json={"identifier": "10.48550/arXiv.1706.03762"})
    assert response.status_code == 200
    body = AddPaperResponse.model_validate(response.json())
    assert body.created is True
    paper = body.paper
    assert paper.ids.doi == "10.48550/arxiv.1706.03762"  # normalized lowercase
    assert paper.is_seed is True
    assert paper.min_depth == 0
    assert paper.status == PaperStatus.QUEUED
    assert paper.added_by == TEST_USER.id
    assert paper.queue is not None
    assert paper.queue.state == QueueItemState.QUEUED
    assert paper.queue.priority == Priority.USER_ADDED
    assert paper.queue.depth == 0
    assert paper.queue.position == 1

    stored = (
        await db.execute(select(Paper).where(Paper.doi == "10.48550/arxiv.1706.03762"))
    ).scalar_one()
    assert stored.id == paper.id
    runs = (
        (await db.execute(select(ExplorationRun).where(ExplorationRun.seed_paper_id == stored.id)))
        .scalars()
        .all()
    )
    assert len(runs) == 1
    assert runs[0].max_depth == 1  # seeded exploration.max_depth (migration 0006, C1)
    assert runs[0].state.value == "active"
    items = (
        (await db.execute(select(QueueItem).where(QueueItem.paper_id == stored.id))).scalars().all()
    )
    assert len(items) == 1
    assert items[0].kind == QueueItemKind.PROCESS
    assert items[0].exploration_run_id == runs[0].id
    assert items[0].enqueued_by == TEST_USER.id


@pytest.mark.parametrize(
    "identifier,field,value",
    [
        ("2101.00001", "arxiv_id", "2101.00001"),
        ("https://arxiv.org/abs/2101.00001v3", "arxiv_id", "2101.00001"),
        ("hep-th/9901001", "arxiv_id", "hep-th/9901001"),
        ("12345678", "pmid", "12345678"),
        ("PMC1234567", "pmcid", "PMC1234567"),
        ("https://www.ncbi.nlm.nih.gov/pubmed/12345678", "pmid", "12345678"),
        ("a" * 40, "s2_id", "a" * 40),
        ("https://doi.org/10.1038/Nature12373", "doi", "10.1038/nature12373"),
        (
            "https://www.biorxiv.org/content/10.1101/2020.05.01.123456v2",
            "doi",
            "10.1101/2020.05.01.123456",
        ),
    ],
)
async def test_add_paper_identifier_forms(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    identifier: str,
    field: str,
    value: str,
) -> None:
    response = await client.post("/api/v1/papers", json={"identifier": identifier})
    assert response.status_code == 200
    body = AddPaperResponse.model_validate(response.json())
    assert body.created is True
    assert getattr(body.paper.ids, field) == value


async def test_add_paper_rejects_invalid_identifier(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.post(
        "/api/v1/papers", json={"identifier": "not an identifier at all !!!"}
    )
    assert response.status_code == 422
    response = await client.post("/api/v1/papers", json={"identifier": ""})
    assert response.status_code == 422


async def test_add_paper_twice_returns_existing_without_duplicate(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    first = AddPaperResponse.model_validate(
        (await client.post("/api/v1/papers", json={"identifier": "10.1234/abc"})).json()
    )
    second_response = await client.post(
        "/api/v1/papers", json={"identifier": "https://doi.org/10.1234/ABC"}
    )
    assert second_response.status_code == 200
    second = AddPaperResponse.model_validate(second_response.json())
    assert second.created is False
    assert second.paper.id == first.paper.id
    papers = (await db.execute(select(Paper))).scalars().all()
    assert len(papers) == 1
    items = (await db.execute(select(QueueItem))).scalars().all()
    assert len(items) == 1  # the enqueuer updated the open item instead of inserting
    # the re-add reuses the seed's active exploration run instead of creating a second one
    runs = (await db.execute(select(ExplorationRun))).scalars().all()
    assert len(runs) == 1
    assert runs[0].state.value == "active"
    assert items[0].exploration_run_id == runs[0].id


async def test_add_paper_makes_existing_paper_a_seed(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    existing = await _paper(
        db, title="Explored Ref", doi="10.5555/ref", is_seed=False, min_depth=2, added_by=None
    )
    response = await client.post("/api/v1/papers", json={"identifier": "10.5555/ref"})
    assert response.status_code == 200
    body = AddPaperResponse.model_validate(response.json())
    assert body.created is False
    assert body.paper.id == existing.id
    assert body.paper.is_seed is True
    assert body.paper.min_depth == 0
    assert body.paper.added_by == TEST_USER.id
    assert body.paper.queue is not None
    assert body.paper.queue.priority == Priority.USER_ADDED
    assert body.paper.queue.depth == 0


async def test_add_paper_by_publisher_url_creates_placeholder(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    url = "https://www.nature.com/articles/s41586-021-03819-2"
    response = await client.post("/api/v1/papers", json={"identifier": url})
    assert response.status_code == 200
    body = AddPaperResponse.model_validate(response.json())
    assert body.created is True
    assert body.paper.ids.is_empty()
    assert body.paper.is_seed is True
    assert body.paper.queue is not None and body.paper.queue.priority == Priority.USER_ADDED
    landing = [a for a in body.paper.artifacts if a.kind == ArtifactKind.LANDING_URL]
    assert len(landing) == 1 and landing[0].url == url and landing[0].source == SourceName.HUMAN
    # the placeholder row carries the landing artifact (that is what the resolve step reads)
    stored = (await db.execute(select(Artifact).where(Artifact.url == url))).scalars().all()
    assert len(stored) == 1 and stored[0].paper_id == body.paper.id

    # adding the same URL again returns the same placeholder, no duplicate
    again = AddPaperResponse.model_validate(
        (await client.post("/api/v1/papers", json={"identifier": url})).json()
    )
    assert again.created is False
    assert again.paper.id == body.paper.id
    assert len((await db.execute(select(Paper))).scalars().all()) == 1


# --------------------------------------------------------------------------- GET /papers
# ---------------------------------------------------------------------------


async def _library(db: AsyncSession) -> dict[str, Paper]:
    seed = await _paper(
        db,
        title="Attention Is All You Need",
        year=2017,
        venue="NeurIPS",
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        is_seed=True,
        min_depth=0,
        doi="10.48550/arxiv.1706.03762",
    )
    await _author(db, seed, "Ashish Vaswani")
    ref = await _paper(
        db,
        title="Deep Residual Learning",
        year=2016,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        is_seed=False,
        min_depth=1,
        doi="10.1109/cvpr.2016.90",
    )
    paywalled = await _paper(
        db,
        title="A Paywalled Study",
        year=2021,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        is_seed=False,
        min_depth=1,
    )
    stub = await _paper(db, title="Stubborn Graph Paper", year=2020, status=PaperStatus.QUEUED)
    # The three processed papers resolved once; the stub never did (R4: hidden by default).
    for processed in (seed, ref, paywalled):
        await _mark_resolved(db, processed)
    # seed cites ref and paywalled; ref cites paywalled too (citing_count of paywalled = 2)
    db.add(Citation(citing_id=seed.id, cited_id=ref.id, sources=["s2"]))
    db.add(Citation(citing_id=seed.id, cited_id=paywalled.id, sources=["s2"]))
    db.add(Citation(citing_id=ref.id, cited_id=paywalled.id, sources=["crossref"]))
    db.add(Citation(citing_id=seed.id, cited_id=None, raw_reference="Doe J. Unknown. 2019."))
    await db.flush()
    return {"seed": seed, "ref": ref, "paywalled": paywalled, "stub": stub}


async def test_list_papers_empty(client: httpx.AsyncClient, authed: None, db: AsyncSession) -> None:
    response = await client.get("/api/v1/papers")
    assert response.status_code == 200
    body = PaperListResponse.model_validate(response.json())
    assert body.items == []
    assert body.next_cursor is None


async def test_list_papers_filters_and_citing_count(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    papers = await _library(db)
    body = PaperListResponse.model_validate((await client.get("/api/v1/papers")).json())
    # R4: only the resolved papers are listed by default; the queued stub needs
    # show_unexplored=true.
    assert len(body.items) == 3
    by_id = {item.id: item for item in body.items}
    assert papers["stub"].id not in by_id
    assert by_id[papers["paywalled"].id].citing_count == 2
    assert by_id[papers["ref"].id].citing_count == 1
    assert by_id[papers["seed"].id].citing_count == 0
    assert by_id[papers["seed"].id].authors[0].name == "Ashish Vaswani"

    everything = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"show_unexplored": "true"})).json()
    )
    assert {i.id for i in everything.items} == {
        papers["seed"].id,
        papers["ref"].id,
        papers["paywalled"].id,
        papers["stub"].id,
    }

    ready = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"status": "ready"})).json()
    )
    assert {i.id for i in ready.items} == {papers["seed"].id, papers["ref"].id}

    seeds = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"is_seed": "true"})).json()
    )
    assert [i.id for i in seeds.items] == [papers["seed"].id]

    pdf = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"pdf_status": "not_found"})).json()
    )
    assert [i.id for i in pdf.items] == [papers["paywalled"].id]

    years = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"year_from": 2020, "year_to": 2021})).json()
    )
    assert {i.id for i in years.items} == {papers["paywalled"].id}

    found = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "ATTENTION"})).json()
    )
    assert [i.id for i in found.items] == [papers["seed"].id]

    # R4 free-form search: an author term, the year term and a quoted phrase.
    by_author = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "vaswani 2017"})).json()
    )
    assert [i.id for i in by_author.items] == [papers["seed"].id]
    by_year = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "2016"})).json()
    )
    assert [i.id for i in by_year.items] == [papers["ref"].id]

    # ILIKE wildcards in q are matched literally
    wildcard = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"q": "%"})).json()
    )
    assert wildcard.items == []


async def test_list_papers_cursor_pagination(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _library(db)
    first = PaperListResponse.model_validate(
        (await client.get("/api/v1/papers", params={"limit": 2})).json()
    )
    assert len(first.items) == 2
    assert first.next_cursor is not None
    second = PaperListResponse.model_validate(
        (
            await client.get("/api/v1/papers", params={"limit": 2, "cursor": first.next_cursor})
        ).json()
    )
    assert len(second.items) == 1  # 3 resolved papers in total; the stub is not listed
    assert {i.id for i in first.items}.isdisjoint(i.id for i in second.items)
    assert second.next_cursor is None
    assert (await client.get("/api/v1/papers", params={"cursor": "nope"})).status_code == 422
    assert (await client.get("/api/v1/papers", params={"cursor": "-1"})).status_code == 422


# --------------------------------------------------------------------------- GET /papers/{id}
# ---------------------------------------------------------------------------


async def test_get_paper_detail(client: httpx.AsyncClient, authed: None, db: AsyncSession) -> None:
    papers = await _library(db)
    seed = papers["seed"]
    await _queue_item(db, seed, state=QueueItemState.QUEUED, priority=40, depth=0)
    artifact = Artifact(
        paper_id=seed.id,
        kind=ArtifactKind.LANDING_URL,
        url="https://arxiv.org/abs/1706.03762",
        source=SourceName.ARXIV,
    )
    db.add(artifact)
    await db.flush()

    response = await client.get(f"/api/v1/papers/{seed.id}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.title == "Attention Is All You Need"
    assert detail.ids.doi == "10.48550/arxiv.1706.03762"
    assert detail.authors[0].name == "Ashish Vaswani"
    assert {a.kind for a in detail.artifacts} == {ArtifactKind.LANDING_URL}
    assert detail.artifacts[0].url == "https://arxiv.org/abs/1706.03762"
    assert detail.is_seed is True
    assert detail.queue is not None
    assert detail.queue.state == QueueItemState.QUEUED
    assert detail.queue.position == 1
    assert detail.queue.priority == 40


async def test_get_paper_running_queue_status_and_404(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, title="Running one", status=PaperStatus.PDF_SEARCH)
    await _queue_item(
        db,
        paper,
        state=QueueItemState.RUNNING,
        priority=30,
        depth=2,
        current_step=StepName.PDF_SEARCH,
        started_at=datetime.now(UTC),
        heartbeat_at=datetime.now(UTC),
    )
    detail = PaperDetail.model_validate((await client.get(f"/api/v1/papers/{paper.id}")).json())
    assert detail.queue is not None
    assert detail.queue.state == QueueItemState.RUNNING
    assert detail.queue.current_step == "pdf_search"
    assert detail.queue.position is None
    assert detail.queue.started_at is not None

    assert (await client.get(f"/api/v1/papers/{UNKNOWN}")).status_code == 404


async def test_get_paper_without_queue_item_has_none(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(db, title="Idle", status=PaperStatus.READY)
    detail = PaperDetail.model_validate((await client.get(f"/api/v1/papers/{paper.id}")).json())
    assert detail.queue is None


# --------------------------------------------------------------------------- citations
# ---------------------------------------------------------------------------


async def test_citations_out_kinds_and_pagination(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    papers = await _library(db)
    seed = papers["seed"]
    response = await client.get(f"/api/v1/papers/{seed.id}/citations", params={"direction": "out"})
    assert response.status_code == 200
    body = CitationsResponse.model_validate(response.json())
    assert len(body.items) == 3
    by_kind = {edge.kind: edge for edge in body.items}
    # both resolved edges are "library" here (both cited papers are processed); the stub kind is
    # covered by test_citations_stub_kind_for_queued_target
    library_edges = [e for e in body.items if e.kind == CitationTargetKind.LIBRARY]
    assert {e.cited.id for e in library_edges if e.cited} == {
        papers["ref"].id,
        papers["paywalled"].id,
    }
    unresolved = by_kind[CitationTargetKind.UNRESOLVED]
    assert unresolved.cited is None
    assert unresolved.raw_reference == "Doe J. Unknown. 2019."
    for edge in body.items:
        assert edge.citing.id == seed.id
    assert all(edge.sources for edge in library_edges)  # s2/crossref labels on resolved edges


async def test_citations_stub_kind_for_queued_target(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    papers = await _library(db)
    seed, stub = papers["seed"], papers["stub"]
    db.add(Citation(citing_id=seed.id, cited_id=stub.id, sources=["s2"]))
    await db.flush()
    body = CitationsResponse.model_validate(
        (await client.get(f"/api/v1/papers/{seed.id}/citations")).json()
    )
    stub_edge = next(e for e in body.items if e.cited is not None and e.cited.id == stub.id)
    assert stub_edge.kind == CitationTargetKind.STUB
    assert stub_edge.cited is not None and stub_edge.cited.status == PaperStatus.QUEUED


async def test_citations_in_lists_in_library_citers(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    papers = await _library(db)
    paywalled = papers["paywalled"]
    body = CitationsResponse.model_validate(
        (
            await client.get(f"/api/v1/papers/{paywalled.id}/citations", params={"direction": "in"})
        ).json()
    )
    assert len(body.items) == 2
    assert {e.citing.id for e in body.items} == {papers["seed"].id, papers["ref"].id}
    for edge in body.items:
        assert edge.cited is not None and edge.cited.id == paywalled.id
        assert edge.kind == CitationTargetKind.LIBRARY

    # default direction is out; invalid direction and unknown paper are 422/404
    out = CitationsResponse.model_validate(
        (await client.get(f"/api/v1/papers/{papers['seed'].id}/citations")).json()
    )
    assert len(out.items) == 3
    assert (
        await client.get(
            f"/api/v1/papers/{papers['seed'].id}/citations", params={"direction": "sideways"}
        )
    ).status_code == 422
    assert (await client.get(f"/api/v1/papers/{UNKNOWN}/citations")).status_code == 404


async def test_citations_cursor_pagination(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    papers = await _library(db)
    seed = papers["seed"]
    for n in range(5):
        target = await _paper(db, title=f"Extra ref {n}")
        db.add(Citation(citing_id=seed.id, cited_id=target.id))
    await db.flush()
    first = CitationsResponse.model_validate(
        (await client.get(f"/api/v1/papers/{seed.id}/citations", params={"limit": 4})).json()
    )
    assert len(first.items) == 4 and first.next_cursor is not None
    second = CitationsResponse.model_validate(
        (
            await client.get(
                f"/api/v1/papers/{seed.id}/citations",
                params={"limit": 4, "cursor": first.next_cursor},
            )
        ).json()
    )
    assert len(second.items) == 4
    assert {e.id for e in first.items}.isdisjoint(e.id for e in second.items)
    assert second.next_cursor is None


# --------------------------------------------------------------------------- POST /papers/{id}/pdf
# ---------------------------------------------------------------------------


async def test_upload_pdf_attaches_artifact_and_enqueues_resume(
    api_app: FastAPI, client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await _paper(
        db,
        title="Paywalled",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        min_depth=1,
        doi="10.5555/pay",
    )
    parked = await _queue_item(
        db, paper, state=QueueItemState.PARKED, priority=40, depth=1, kind=QueueItemKind.PROCESS
    )
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("paper.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == 200
    body = PdfUploadResponse.model_validate(response.json())
    assert body.paper.id == paper.id
    assert body.paper.pdf_status == PdfStatus.UPLOADED
    assert body.artifact.kind == ArtifactKind.PDF
    assert body.artifact.source == SourceName.UPLOAD
    assert body.artifact.label == "paper.pdf"
    sha = hashlib.sha256(PDF_BYTES).hexdigest()
    assert body.artifact.sha256 == sha
    assert body.artifact.storage_key == f"pdf/{sha[:2]}/{sha[2:4]}/{sha}.pdf"
    # the blob really landed in the store
    store = api_app.state.blob_store
    assert await store.exists(body.artifact.storage_key)
    assert await store.get(body.artifact.storage_key) == PDF_BYTES
    # the parked item was reused (not duplicated) and re-queued as resume_after_pdf
    # (the enqueue is a raw SQL upsert, so refresh the ORM row before asserting on it)
    await db.refresh(parked)
    items = (
        (await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))).scalars().all()
    )
    assert len(items) == 1
    assert items[0].id == parked.id
    assert parked.state == QueueItemState.QUEUED
    assert parked.kind == QueueItemKind.RESUME_AFTER_PDF
    assert parked.priority == Priority.RESUME_AFTER_PDF
    assert parked.depth == 1
    assert parked.enqueued_by == TEST_USER.id


async def test_upload_pdf_unknown_paper_404_and_invalid_pdf_422(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.post(
        f"/api/v1/papers/{UNKNOWN}/pdf",
        files={"file": ("p.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == 404

    paper = await _paper(db, title="Some paper")
    html = b"<html><body>not a pdf</body></html>" + b" " * 11_000
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("p.pdf", html, "text/html")},
    )
    assert response.status_code == 422
    tiny = b"%PDF-1.4 too small"
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("p.pdf", tiny, "application/pdf")},
    )
    assert response.status_code == 422
    # nothing was attached and nothing was enqueued
    assert (
        await db.execute(select(Artifact).where(Artifact.paper_id == paper.id))
    ).scalars().all() == []
    assert (
        await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalars().all() == []


# --------------------------------------------------------------------------- review fixes
# ---------------------------------------------------------------------------


def test_normalize_url_canonicalizes() -> None:
    from paperz.pipeline.upsert import normalize_url

    assert (
        normalize_url("HTTPS://WWW.Nature.COM:443/articles/x-1/#ref")
        == "https://www.nature.com/articles/x-1"
    )
    assert normalize_url("http://example.org:80/a/") == "http://example.org/a"
    assert normalize_url("http://example.org:8080/a/") == "http://example.org:8080/a"
    assert normalize_url("https://example.org/") == "https://example.org"
    assert normalize_url("https://example.org/a?b=1&c=2#frag") == "https://example.org/a?b=1&c=2"
    assert normalize_url("https://example.org/a") == "https://example.org/a"


async def test_publisher_url_normalized_before_lookup_and_storage(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """A differently-spelled variant of the same publisher URL (scheme/host case, default port,
    trailing slash, fragment) dedups to the same placeholder paper; the stored artifact carries
    the normalized URL."""
    url = "https://www.nature.com/articles/s41586-021-03819-2"
    first = AddPaperResponse.model_validate(
        (await client.post("/api/v1/papers", json={"identifier": url})).json()
    )
    assert first.created is True
    variant = "HTTPS://WWW.NATURE.COM:443/articles/s41586-021-03819-2/#supplement"
    second_response = await client.post("/api/v1/papers", json={"identifier": variant})
    assert second_response.status_code == 200
    second = AddPaperResponse.model_validate(second_response.json())
    assert second.created is False
    assert second.paper.id == first.paper.id
    assert len((await db.execute(select(Paper))).scalars().all()) == 1
    artifacts = (await db.execute(select(Artifact))).scalars().all()
    landing = [a for a in artifacts if a.kind == ArtifactKind.LANDING_URL]
    assert len(landing) == 1
    assert landing[0].url == url  # normalized form stored


async def test_concurrent_adds_of_same_identifier_yield_one_paper_one_item_one_active_run(
    committed_db: CommittedDB,
) -> None:
    """Two sessions running the route's add sequence for the same DOI concurrently (advisory
    lock -> find_existing -> upsert -> active-run reuse -> enqueue, committed) must yield one
    paper, one open queue item and one active exploration run."""
    import asyncio
    import uuid

    from paperz.api.papers import _active_run_for_seed, _advisory_lock
    from paperz.contracts.domain import ExplorationRunState, UserRole
    from paperz.contracts.sources import ExternalIds, SourcePaper, UnresolvedUrl
    from paperz.models.users import User
    from paperz.pipeline.dedup import find_existing
    from paperz.pipeline.identifiers import parse_identifier
    from paperz.pipeline.upsert import identifier_lock_key, upsert_paper
    from paperz.queue.enqueue import PgEnqueuer

    doi = "10.5555/concurrent.run"
    user = User(
        id=uuid.uuid4(),
        email=f"t8b-race-{uuid.uuid4()}@example.com",
        password_hash="not-a-real-hash",
        name="Race User",
        role=UserRole.MEMBER,
    )
    async with committed_db.sm() as session, session.begin():
        session.add(user)
    barrier = asyncio.Barrier(2)

    async def add() -> tuple[UUID, UUID]:
        sm = committed_db.sm
        async with sm() as session, session.begin():
            parsed = parse_identifier(doi)
            assert not isinstance(parsed, UnresolvedUrl)
            await find_existing(session, parsed)  # unlocked pre-check
            await barrier.wait()  # both sessions have looked up before either locks/inserts
            await _advisory_lock(session, identifier_lock_key(parsed.kind, parsed.value))
            existing = await find_existing(session, parsed)  # re-check under the lock
            if existing is not None:
                paper = existing
            else:
                result = await upsert_paper(
                    session,
                    SourcePaper(source=SourceName.HUMAN, ids=ExternalIds(doi=doi)),
                    is_seed=True,
                    min_depth=0,
                    added_by=user.id,
                )
                paper = result.paper
            run = await _active_run_for_seed(session, paper.id)
            if run is None:
                run = ExplorationRun(seed_paper_id=paper.id, max_depth=2)
                session.add(run)
                await session.flush()
            await PgEnqueuer(session)(
                paper_id=paper.id,
                kind=QueueItemKind.PROCESS,
                priority=Priority.USER_ADDED,
                depth=0,
                exploration_run_id=run.id,
                enqueued_by=user.id,
            )
            committed_db.paper_ids.append(paper.id)
            return paper.id, run.id

    try:
        (paper_a, run_a), (paper_b, run_b) = await asyncio.gather(add(), add())
        assert paper_a == paper_b
        assert run_a == run_b
        async with committed_db.sm() as session:
            papers = (await session.execute(select(Paper).where(Paper.doi == doi))).scalars().all()
            items = (
                (
                    await session.execute(
                        select(QueueItem).where(
                            QueueItem.paper_id == paper_a,
                            QueueItem.state.in_(
                                [
                                    QueueItemState.QUEUED,
                                    QueueItemState.RUNNING,
                                    QueueItemState.PARKED,
                                ]
                            ),
                        )
                    )
                )
                .scalars()
                .all()
            )
            runs = (
                (
                    await session.execute(
                        select(ExplorationRun).where(
                            ExplorationRun.seed_paper_id == paper_a,
                            ExplorationRun.state == ExplorationRunState.ACTIVE,
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert len(papers) == 1
        assert len(items) == 1
        assert len(runs) == 1
    finally:
        async with committed_db.sm() as session, session.begin():
            await session.execute(delete(User).where(User.id == user.id))


async def test_upload_streams_body_and_rejects_oversize_early(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upload body is read in chunks and rejected with 422 as soon as it exceeds the cap —
    the route never buffers the whole body (cap shrunk via monkeypatch; the number of bytes the
    route actually read is counted through ``UploadFile.read``)."""
    from starlette.datastructures import UploadFile

    import paperz.api.papers as papers_api
    from paperz.pipeline import pdf_fetch

    cap = 1024
    monkeypatch.setattr(pdf_fetch, "MAX_PDF_BYTES", cap)
    monkeypatch.setattr(papers_api, "UPLOAD_CHUNK_BYTES", 512)
    read_bytes = 0
    original_read = UploadFile.read

    async def counting_read(self: UploadFile, size: int = -1) -> bytes:
        nonlocal read_bytes
        data = await original_read(self, size)
        read_bytes += len(data)
        return data

    monkeypatch.setattr(UploadFile, "read", counting_read)

    paper = await _paper(db, title="big upload")
    body = b"%PDF-1.4\n" + b"x" * 100_000
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("big.pdf", body, "application/pdf")},
    )
    assert response.status_code == 422, response.text
    # stopped at the first chunk past the cap, not after reading all 100 KB
    assert read_bytes <= cap + 512
    assert read_bytes < len(body)
    # nothing attached, nothing enqueued
    assert (
        await db.execute(select(Artifact).where(Artifact.paper_id == paper.id))
    ).scalars().all() == []
    assert (
        await db.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalars().all() == []


async def test_upload_rejects_html_content_type_even_with_pdf_magic(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    """The upload's declared content type is passed to ``attach_uploaded_pdf``: a body with
    valid ``%PDF-`` magic and size but an HTML content type is rejected with 422."""
    paper = await _paper(db, title="sneaky")
    payload = b"%PDF-1.4\n" + b"x" * 11_000  # valid magic and size
    response = await client.post(
        f"/api/v1/papers/{paper.id}/pdf",
        files={"file": ("page.html", payload, "text/html")},
    )
    assert response.status_code == 422
    assert "HTML" in response.json()["detail"]
    assert (
        await db.execute(select(Artifact).where(Artifact.paper_id == paper.id))
    ).scalars().all() == []
