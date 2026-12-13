"""L2 — library-only scoping and write guards (sprint 6, library model).

Every read scope hides references (papers with ``in_library = false``) — search (all modes,
filters, passages), labels (counts, label pages, pool listings, suggestions, dedup inputs,
backfill), review builds, Needs PDF / ``pdf-research``, admin staleness and bulk reprocess —
and the graph/cited-by rules (reference nodes, edges from library citers only, cited-by = library
citers). ``GET /papers/{id}`` is strict for a reference: identity, metadata, abstract, links,
``discovered_from`` and ``cited_by_count`` stay; every analysis output is hidden. The write
endpoints answer 409 ``not_in_library`` on a reference. Query-count tests pin the touched list
endpoints to a constant number of SELECTs (no N+1).

All tests run against the per-worktree Postgres inside a rolled-back transaction.
"""

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.reprocess import papers_for_filter
from paperz.admin.staleness import stale_paper_ids
from paperz.api.search import get_llm_client
from paperz.contracts.domain import ArtifactKind, PaperStatus, PdfStatus
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.core.blobstore import LocalBlobStore
from paperz.graph.local import local_graph
from paperz.labels.candidates import select_candidates
from paperz.labels.dedup import example_titles_for_label
from paperz.models.analysis import PaperClassification
from paperz.models.annotations import Annotation
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.users import UserPaperState
from paperz.reviews.queries import (
    label_paper_rows,
    library_citation_keys,
    pending_label_count,
    pending_labels,
    pending_paper_count,
)
from paperz.schemas.admin import ReprocessFilter
from paperz.schemas.graph import GraphScope
from paperz.schemas.papers import PaperDetail
from tests.test_api_analysis_support import (
    make_artifact,
    make_citation,
    make_citation_type,
    make_classification,
    make_paper,
    make_summary,
)
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_search_support import (
    StaticEmbedLlm,
    make_chunk,
    make_paper_type,
    refresh_chunk_tsv,
    unit,
)
from tests.test_search_support import (
    make_paper as search_paper,
)

pytestmark = pytest.mark.db

UNKNOWN = UUID("00000000-0000-4000-8000-000000000000")

PDF_BYTES = (
    b"%PDF-1.4\n"
    + b"% a plausible test pdf payload, padded past the 10 KB minimum\n"
    + b"x" * 11_000
)

RECT = {"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}


@pytest.fixture
def fake_llm(api_app: FastAPI) -> Iterator[StaticEmbedLlm]:
    """Override the search LLM dependency with a fake whose embed returns a fixed vector."""
    llm = StaticEmbedLlm(unit(0))
    api_app.dependency_overrides[get_llm_client] = lambda: llm
    yield llm
    api_app.dependency_overrides.pop(get_llm_client, None)


@pytest.fixture
def select_counter(api_app: FastAPI) -> Iterator[dict[str, int]]:
    """Counts the SELECT statements executed on the app's engine while the fixture is active."""
    counter = {"selects": 0}
    sync_engine = api_app.state.engine.sync_engine

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):  # type: ignore[no-untyped-def]
        if statement.lstrip().upper().startswith("SELECT"):
            counter["selects"] += 1

    event.listen(sync_engine, "before_cursor_execute", before_cursor_execute)
    yield counter
    event.remove(sync_engine, "before_cursor_execute", before_cursor_execute)


async def _reference(db: AsyncSession, title: str = "A reference", **kwargs: Any) -> Paper:
    """A reference: not in the library, never processed by default."""
    kwargs.setdefault("status", PaperStatus.UNPROCESSED)
    kwargs.setdefault("pdf_status", PdfStatus.UNKNOWN)
    return await make_paper(db, title=title, in_library=False, **kwargs)


async def _pool_with_label(db: AsyncSession, name: str = "L2 pool") -> tuple[LabelPool, Label]:
    pool = LabelPool(name=name, description="pool", auto_label=True)
    db.add(pool)
    await db.flush()
    label = Label(
        pool_id=pool.id, name="alpha", description="a label", created_by=LabelCreatedBy.LLM
    )
    db.add(label)
    await db.flush()
    return pool, label


async def _paper_label(db: AsyncSession, paper: Paper, label: Label) -> PaperLabel:
    row = PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.LLM)
    db.add(row)
    await db.flush()
    return row


# --------------------------------------------------------------------------- strict detail
# ---------------------------------------------------------------------------


async def _analysed_library_paper(db: AsyncSession, title: str = "Library paper") -> Paper:
    paper = await make_paper(db, title=title, abstract="An abstract about quixotic methods.")
    method = await make_paper_type(db, "l2_method")
    await make_classification(db, paper, method)
    await make_summary(db, paper, method, tldr="A tldr.")
    return paper


async def _reference_with_stored_analysis(db: AsyncSession, **kwargs: Any) -> Paper:
    """A reference carrying every analysis row the old exploration could have left behind."""
    ref = await _reference(db, title="Reference paper", abstract="Reference abstract.", **kwargs)
    method = await make_paper_type(db, "l2_method")
    await make_classification(db, ref, method)
    await make_summary(db, ref, method, tldr="Hidden tldr.")
    return ref


async def test_detail_of_a_reference_is_strict(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    library = await _analysed_library_paper(db)
    ref = await _reference_with_stored_analysis(db, doi="10.5555/ref", discovered_from=library.id)
    # stored rows on the reference: label, note, stored PDF + annotation, outgoing citation
    _pool, label = await _pool_with_label(db)
    await _paper_label(db, ref, label)
    db.add(UserPaperState(user_id=TEST_USER.id, paper_id=ref.id, note_md="my note"))
    pdf = await make_artifact(db, ref, ArtifactKind.PDF, storage_key="pdfs/ref.pdf")
    db.add(
        Annotation(
            paper_id=ref.id,
            artifact_id=pdf.id,
            user_id=TEST_USER.id,
            page=1,
            rects=[RECT],
            quote="hidden quote",
        )
    )
    other = await make_paper(db, title="Other library paper")
    await make_citation(db, ref, other)  # the reference's own outgoing edge
    # cited by one library paper and one reference
    await make_citation(db, library, ref)
    ref_citer = await _reference(db, title="Reference citer")
    await make_citation(db, ref_citer, ref)
    await db.flush()

    response = await client.get(f"/api/v1/papers/{ref.id}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    # identity, metadata, abstract, identifiers, links stay
    assert detail.in_library is False
    assert detail.title == "Reference paper"
    assert detail.abstract == "Reference abstract."
    assert detail.ids.doi == "10.5555/ref"
    assert detail.status is PaperStatus.UNPROCESSED
    assert detail.discovered_from == library.id
    assert any(a.kind is ArtifactKind.PDF for a in detail.artifacts)
    # cited_by_count counts library citers only (the reference citer does not count)
    assert detail.cited_by_count == 1
    # every analysis output is hidden (the rows exist but are not returned)
    assert detail.classification is None
    assert detail.summary is None
    assert detail.sections == []
    assert detail.analysis_status is None
    assert detail.analysis_outputs == []
    assert detail.labels == []
    assert detail.queue is None
    assert detail.reader is None
    assert detail.annotation_count == 0
    assert detail.reference_counts is None
    assert detail.note_preview is None

    # the library paper's detail is unchanged (full analysis visible)
    response = await client.get(f"/api/v1/papers/{library.id}")
    detail = PaperDetail.model_validate(response.json())
    assert detail.in_library is True
    assert detail.classification is not None
    assert detail.summary is not None and detail.summary.tldr == "A tldr."
    assert detail.analysis_status is not None
    assert detail.reference_counts is not None


# --------------------------------------------------------------------------- cited by / references
# ---------------------------------------------------------------------------


async def test_cited_by_lists_library_citers_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    library = await make_paper(db, title="Library citer")
    other = await make_paper(db, title="Other library citer")
    ref_citer = await _reference(db, title="Reference citer")
    target = await _reference(db, title="Cited reference")
    await make_citation(db, library, target)
    await make_citation(db, other, target)
    await make_citation(db, ref_citer, target)  # a reference citing the reference
    await db.flush()

    response = await client.get(f"/api/v1/papers/{target.id}/citations", params={"direction": "in"})
    assert response.status_code == 200
    items = response.json()["items"]
    assert {item["citing"]["id"] for item in items} == {str(library.id), str(other.id)}
    assert all(item["citing"]["in_library"] is True for item in items)

    # a library paper's references are unchanged: all of them, each with its in_library
    await make_citation(db, library, await _reference(db, title="Ref of library"))
    await make_citation(db, library, await make_paper(db, title="Library ref of library"))
    await db.flush()
    response = await client.get(
        f"/api/v1/papers/{library.id}/citations", params={"direction": "out"}
    )
    items = response.json()["items"]
    assert len(items) == 3
    kinds = {item["kind"] for item in items}
    assert kinds == {"library", "stub"}
    for item in items:
        if item["cited"] is None:
            continue
        assert item["cited"]["in_library"] == (item["kind"] == "library")
    # a reference target carries no analysis outputs in the edge payload
    ref_target = next(item for item in items if item["kind"] == "stub")
    assert ref_target["cited"]["primary_type"] is None


async def test_cited_by_count_on_list_rows_counts_library_citers(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    target = await _reference(db, title="Target")
    await make_citation(db, await make_paper(db, title="L1"), target)
    await make_citation(db, await _reference(db, title="R1"), target)
    response = await client.get("/api/v1/papers")
    assert response.status_code == 200
    # the reference is not in the library list at all; the count check is on the detail
    response = await client.get(f"/api/v1/papers/{target.id}")
    assert PaperDetail.model_validate(response.json()).cited_by_count == 1


# --------------------------------------------------------------------------- search is library-only
# ---------------------------------------------------------------------------


async def _search_fixture(db: AsyncSession) -> tuple[Paper, Paper]:
    """A library paper and a reference that would both match a "quixotic" query."""
    lib = await search_paper(
        db,
        title="Quixotic library paper",
        abstract="A paper about quixotic methods.",
        embedding=unit(0),
    )
    ref = await search_paper(
        db,
        title="Quixotic reference",
        abstract="A reference about quixotic things.",
        in_library=False,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        embedding=unit(0),
    )
    # a chunk and an annotation on the reference only: passages must not leak either
    await make_chunk(db, ref, text="quixotic passage in the reference chunk")
    await refresh_chunk_tsv(db, ref.id)
    pdf = await make_artifact(db, ref, ArtifactKind.PDF, storage_key="pdfs/ref.pdf")
    db.add(
        Annotation(
            paper_id=ref.id,
            artifact_id=pdf.id,
            user_id=TEST_USER.id,
            page=1,
            rects=[RECT],
            quote="quixotic annotation quote",
        )
    )
    await db.flush()
    return lib, ref


async def test_search_fulltext_excludes_references(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, fake_llm: StaticEmbedLlm
) -> None:
    lib, _ref = await _search_fixture(db)
    for mode in ("fulltext", "hybrid", "semantic"):
        response = await client.get("/api/v1/search", params={"q": "quixotic", "mode": mode})
        assert response.status_code == 200
        ids = {r["paper"]["id"] for r in response.json()["results"]}
        assert ids == {str(lib.id)}, mode
    # scope=all searches the same library-only set
    response = await client.get("/api/v1/search", params={"q": "quixotic", "scope": "all"})
    assert {r["paper"]["id"] for r in response.json()["results"]} == {str(lib.id)}
    # no passage of the reference leaks (chunk or annotation)
    response = await client.get("/api/v1/search", params={"q": "quixotic", "mode": "fulltext"})
    for result in response.json()["results"]:
        assert result["paper"]["id"] == str(lib.id)
        assert result["passages"] == []


async def test_search_filters_exclude_references(
    client: httpx.AsyncClient, authed: None, db: AsyncSession, fake_llm: StaticEmbedLlm
) -> None:
    lib, ref = await _search_fixture(db)
    _pool, label = await _pool_with_label(db)
    await _paper_label(db, lib, label)
    await _paper_label(db, ref, label)
    method = await make_paper_type(db, "l2_method")
    await make_classification(db, lib, method)
    await make_classification(db, ref, method)
    # a library paper citing the reference
    citer = await search_paper(db, title="Quixotic citer", abstract="quixotic citing paper")
    await make_citation(db, citer, ref)
    await db.flush()

    # label filter
    response = await client.get(
        "/api/v1/search", params={"q": "quixotic", "label_id": str(label.id)}
    )
    assert {r["paper"]["id"] for r in response.json()["results"]} == {str(lib.id)}
    # type filter
    response = await client.get("/api/v1/search", params={"q": "quixotic", "type": "l2_method"})
    assert {r["paper"]["id"] for r in response.json()["results"]} == {str(lib.id)}
    # status filter (the reference is ready too — only library papers may match)
    response = await client.get(
        "/api/v1/search", params={"q": "quixotic", "status": PaperStatus.READY.value}
    )
    ids = {r["paper"]["id"] for r in response.json()["results"]}
    assert str(ref.id) not in ids
    assert ids == {str(lib.id), str(citer.id)}
    # cites filter: only the library citer cites the reference
    response = await client.get("/api/v1/search", params={"q": "quixotic", "cites": str(ref.id)})
    assert {r["paper"]["id"] for r in response.json()["results"]} == {str(citer.id)}


async def test_search_query_count_is_constant_in_result_size(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    fake_llm: StaticEmbedLlm,
    select_counter: dict[str, int],
) -> None:
    """No N+1 in GET /search: a page with one matched paper costs the same SELECTs as a page
    with several (chunks, annotations, authors, types and chips are all batched)."""
    one = await search_paper(db, title="Quixotic one", abstract="quixotic")
    await make_chunk(db, one, text="quixotic chunk one")
    await refresh_chunk_tsv(db, one.id)
    others = [
        await search_paper(db, title=f"Quixotic many {i}", abstract="quixotic") for i in range(3)
    ]
    for i, paper in enumerate(others):
        for j in range(3):
            await make_chunk(db, paper, text=f"quixotic chunk {i}-{j}", ordinal=j)
        await refresh_chunk_tsv(db, paper.id)
    await db.flush()

    select_counter["selects"] = 0
    response = await client.get("/api/v1/search", params={"q": "quixotic", "mode": "hybrid"})
    assert response.status_code == 200
    assert len(response.json()["results"]) == 4
    selects_many = select_counter["selects"]

    select_counter["selects"] = 0
    response = await client.get(
        "/api/v1/search", params={"q": "quixotic", "mode": "hybrid", "limit": 1}
    )
    assert response.status_code == 200
    assert len(response.json()["results"]) == 1
    selects_one = select_counter["selects"]
    assert selects_many > 0
    assert selects_one == selects_many


# ------------------------------------------------------------- labels are library-only
# ---------------------------------------------------------------------------


async def test_label_counts_pages_and_pools_count_library_papers_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    lib = await make_paper(db, title="Labelled library paper")
    ref = await _reference(db, title="Labelled reference")
    pool, label = await _pool_with_label(db)
    await _paper_label(db, lib, label)
    await _paper_label(db, ref, label)
    await db.flush()

    # sidebar counts
    response = await client.get("/api/v1/papers/counts")
    counts = response.json()
    assert counts["labels"] == {str(label.id): 1}
    # the label page lists the library paper only
    response = await client.get(f"/api/v1/labels/{label.id}")
    detail = response.json()
    assert [p["paper"]["id"] for p in detail["papers"]] == [str(lib.id)]
    # the pool's label listing counts the library paper only
    response = await client.get(f"/api/v1/label-pools/{pool.id}/labels")
    items = response.json()["items"]
    assert items[0]["paper_count"] == 1


async def test_labelling_backfill_covers_library_papers_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await make_paper(db, title="Backfill library", pdf_status=PdfStatus.FOUND)
    await _reference(
        db, title="Backfill reference", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND
    )
    pool, _label = await _pool_with_label(db)
    await db.flush()
    response = await client.post(
        f"/api/v1/label-pools/{pool.id}/label-papers", json={"estimate_only": True}
    )
    assert response.status_code == 200
    assert response.json()["papers"] == 1  # only the library paper is eligible


async def test_label_suggestions_and_dedup_inputs_use_library_papers_only(
    db: AsyncSession, fake_llm: StaticEmbedLlm
) -> None:
    lib = await make_paper(db, title="Suggestion library paper")
    ref = await _reference(db, title="Suggestion reference paper")
    pool, label_a = await _pool_with_label(db)
    label_b = Label(pool_id=pool.id, name="beta", description="b", created_by=LabelCreatedBy.LLM)
    label_c = Label(pool_id=pool.id, name="gamma", description="c", created_by=LabelCreatedBy.LLM)
    db.add_all([label_b, label_c])
    await db.flush()
    # usage: A on the library paper only, C on the reference only
    await _paper_label(db, lib, label_a)
    await _paper_label(db, ref, label_c)
    for label, vec in ((label_a, unit(1)), (label_b, unit(0)), (label_c, unit(1))):
        label.embedding = vec
        label.embedding_model = DEFAULT_EMBED_MODEL
    await db.flush()

    # dedup example titles: library paper only
    titles = await example_titles_for_label(db, label_c.id)
    assert titles == []  # the reference's row does not feed the dedup prompt
    titles = await example_titles_for_label(db, label_a.id)
    assert titles == ["Suggestion library paper"]

    # candidate selection (large-pool rule): the most-used ranking counts library papers only,
    # so C (used by the reference alone) is not appended, A (library-used) is.
    candidates = await select_candidates(
        db,
        labels=[label_a, label_b, label_c],
        aliases=[],
        llm=fake_llm,
        embed_model=DEFAULT_EMBED_MODEL,
        paper_embedding=lambda: _async_value(unit(0)),
        top_k=1,
    )
    names = {c.name for c in candidates}
    assert "beta" in names  # top-1 by similarity
    assert "alpha" in names  # most-used on a library paper
    assert "gamma" not in names  # used only by a reference


async def _async_value(value: Any) -> Any:
    return value


async def test_label_papers_query_count_is_constant(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    select_counter: dict[str, int],
) -> None:
    """No N+1 in GET /labels/{id}: one labelled paper vs five costs the same SELECTs."""
    _pool, label = await _pool_with_label(db)
    one = await make_paper(db, title="One labelled")
    await _paper_label(db, one, label)
    others = [await make_paper(db, title=f"Labelled {i}") for i in range(4)]
    for paper in others:
        await _paper_label(db, paper, label)
    await db.flush()

    select_counter["selects"] = 0
    response = await client.get(f"/api/v1/labels/{label.id}", params={"limit": 1})
    assert len(response.json()["papers"]) == 1
    selects_one = select_counter["selects"]
    select_counter["selects"] = 0
    response = await client.get(f"/api/v1/labels/{label.id}", params={"limit": 5})
    assert len(response.json()["papers"]) == 5
    selects_five = select_counter["selects"]
    assert selects_one == selects_five


# ------------------------------------------------------------- reviews are library-only
# ---------------------------------------------------------------------------


async def test_review_queries_consider_library_papers_only(db: AsyncSession) -> None:
    lib = await make_paper(db, title="Reviewed library paper", citation_key="lib2026")
    ref = await _reference(db, title="Reviewed reference", citation_key="ref2026")
    _pool, label = await _pool_with_label(db)
    await _paper_label(db, lib, label)
    await _paper_label(db, ref, label)
    # a second label carried only by a reference
    only_ref_label = Label(
        pool_id=_pool.id, name="only-ref", description="x", created_by=LabelCreatedBy.LLM
    )
    db.add(only_ref_label)
    await db.flush()
    await _paper_label(db, ref, only_ref_label)
    await db.flush()

    assert await pending_label_count(db) == 1  # only the label with a library paper
    assert [row.id for row in await pending_labels(db)] == [label.id]
    assert await pending_paper_count(db, label.id) == 1
    assert await pending_paper_count(db, only_ref_label.id) == 0
    rows = await label_paper_rows(db, label.id)
    assert [r.paper.id for r in rows] == [lib.id]
    assert await library_citation_keys(db) == {"lib2026"}


# --------------------------------------------------------------------------- needs pdf / admin
# ---------------------------------------------------------------------------


async def test_pdf_research_bulk_covers_library_needs_pdf_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    lib = await make_paper(
        db, title="Library needs pdf", status=PaperStatus.NEEDS_PDF, pdf_status=PdfStatus.NOT_FOUND
    )
    ref = await _reference(
        db,
        title="Reference needs pdf",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    await db.flush()
    response = await client.post("/api/v1/papers/pdf-research", json={"estimate_only": True})
    assert response.status_code == 200
    assert response.json()["papers"] == 1
    response = await client.post("/api/v1/papers/pdf-research", json={"estimate_only": False})
    assert response.status_code == 200
    assert response.json()["enqueued"] == 1
    items = (
        (await db.execute(select(QueueItem).where(QueueItem.paper_id.in_([lib.id, ref.id]))))
        .scalars()
        .all()
    )
    assert [item.paper_id for item in items] == [lib.id]


async def test_admin_staleness_and_bulk_reprocess_are_library_only(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    lib = await make_paper(db, title="Stale library paper", pdf_status=PdfStatus.FOUND)
    ref = await _reference(
        db, title="Stale reference", status=PaperStatus.READY, pdf_status=PdfStatus.FOUND
    )
    method = await make_paper_type(db, "l2_method")
    await make_classification(db, lib, method, stale=True)
    await make_classification(db, ref, method, stale=True)
    await db.flush()

    assert await stale_paper_ids(db) == {lib.id}
    for filter_ in ReprocessFilter:
        papers = await papers_for_filter(db, filter_)
        assert all(p.in_library for p in papers)
    all_papers = await papers_for_filter(db, ReprocessFilter.ALL)
    assert {p.id for p in all_papers} == {lib.id}
    stale_papers = await papers_for_filter(db, ReprocessFilter.STALE)
    assert {p.id for p in stale_papers} == {lib.id}

    response = await client.post(
        "/api/v1/admin/reprocess/estimate", json={"filter": "all", "steps": None}
    )
    assert response.status_code == 200
    assert response.json()["papers"] == 1


# ------------------------------------------------------------- write guards: 409 not_in_library
# ---------------------------------------------------------------------------


async def test_write_guards_answer_409_not_in_library(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    lib = await make_paper(db, title="Guarded library paper")
    ref = await _reference(db, title="Guarded reference")
    pdf = await make_artifact(db, ref, ArtifactKind.PDF, storage_key="pdfs/guard-ref.pdf")
    annotation = Annotation(
        paper_id=ref.id,
        artifact_id=pdf.id,
        user_id=TEST_USER.id,
        page=1,
        rects=[RECT],
        quote="guarded quote",
    )
    db.add(annotation)
    ref_citing_edge = await make_citation(db, ref, lib)  # the reference cites the library paper
    await db.flush()

    # PATCH /papers/{id}
    response = await client.patch(f"/api/v1/papers/{ref.id}", json={"primary_type": None})
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # PUT notes
    response = await client.put(f"/api/v1/papers/{ref.id}/notes", json={"note_md": "nope"})
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # POST reprocess
    response = await client.post(f"/api/v1/papers/{ref.id}/reprocess", json={"steps": ["analyze"]})
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # POST pdf upload
    response = await client.post(
        f"/api/v1/papers/{ref.id}/pdf",
        files={"file": ("p.pdf", PDF_BYTES, "application/pdf")},
    )
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # POST per-paper pdf-research
    response = await client.post(f"/api/v1/papers/{ref.id}/pdf-research")
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # POST annotations
    response = await client.post(
        f"/api/v1/papers/{ref.id}/annotations",
        json={"artifact_id": str(pdf.id), "page": 1, "rects": [RECT], "quote": "q"},
    )
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # PATCH + DELETE annotations
    response = await client.patch(f"/api/v1/annotations/{annotation.id}", json={"note_md": "x"})
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    response = await client.delete(f"/api/v1/annotations/{annotation.id}")
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # PATCH citation whose citing paper is the reference
    response = await client.patch(
        f"/api/v1/citations/{ref_citing_edge.id}", json={"types": ["l2_related"]}
    )
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"
    # GET the reference's stored file
    response = await client.get(f"/api/v1/files/{pdf.id}")
    assert response.status_code == 409 and response.json()["detail"] == "not_in_library"

    # no write landed
    assert (
        await db.execute(select(PaperClassification).where(PaperClassification.paper_id == ref.id))
    ).first() is None
    assert (await db.get(UserPaperState, (TEST_USER.id, ref.id))) is None
    assert (await db.execute(select(QueueItem).where(QueueItem.paper_id == ref.id))).first() is None

    # the same writes on a library paper still work (no 409)
    assert (
        await client.patch(f"/api/v1/papers/{lib.id}", json={"primary_type": None})
    ).status_code == 200
    assert (
        await client.put(f"/api/v1/papers/{lib.id}/notes", json={"note_md": "ok"})
    ).status_code == 200
    assert (
        await client.post(f"/api/v1/papers/{lib.id}/reprocess", json={"steps": ["analyze"]})
    ).status_code == 200
    lib_pdf = await make_artifact(db, lib, ArtifactKind.PDF, storage_key="pdfs/guard-lib.pdf")
    await db.flush()
    response = await client.post(
        f"/api/v1/papers/{lib.id}/annotations",
        json={"artifact_id": str(lib_pdf.id), "page": 1, "rects": [RECT], "quote": "q"},
    )
    assert response.status_code == 201
    lib_edge = await make_citation(db, lib, ref)
    ctype = await make_citation_type(db, "l2_related")
    await db.flush()
    response = await client.patch(f"/api/v1/citations/{lib_edge.id}", json={"types": [ctype.key]})
    assert response.status_code == 200


async def test_file_download_of_a_library_paper_still_works(
    api_app: FastAPI, client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    store = LocalBlobStore(api_app.state.settings.blob_dir)
    blob = await store.put(PDF_BYTES, namespace="pdf", ext="pdf")
    lib = await make_paper(db, title="Readable library paper")
    artifact = await make_artifact(
        db, lib, ArtifactKind.PDF, storage_key=blob.key, mime="application/pdf"
    )
    await db.flush()
    response = await client.get(f"/api/v1/files/{artifact.id}")
    assert response.status_code == 200
    assert response.content == PDF_BYTES


# --------------------------------------------------- graph + cited-by query counts
# ---------------------------------------------------------------------------


async def test_graph_query_count_is_constant_in_node_count(
    db: AsyncSession, select_counter: dict[str, int]
) -> None:
    """No N+1 in the graph: an ego graph with one neighbour costs the same SELECTs as one with
    five."""
    center = await make_paper(db, title="Graph center")
    one = await make_paper(db, title="Only neighbour")
    await make_citation(db, center, one)
    await db.flush()
    select_counter["selects"] = 0
    graph = await local_graph(db, scope=GraphScope.EGO, center=center.id, hops=1, cap=100)
    assert len(graph.nodes) == 2
    selects_two = select_counter["selects"]

    others = [await make_paper(db, title=f"Neighbour {i}") for i in range(4)]
    for other in others:
        await make_citation(db, center, other)
    await db.flush()
    select_counter["selects"] = 0
    graph = await local_graph(db, scope=GraphScope.EGO, center=center.id, hops=1, cap=100)
    assert len(graph.nodes) == 6
    selects_six = select_counter["selects"]
    assert selects_two == selects_six


async def test_cited_by_query_count_is_constant_in_edge_count(
    client: httpx.AsyncClient,
    authed: None,
    db: AsyncSession,
    select_counter: dict[str, int],
) -> None:
    """No N+1 in GET /papers/{id}/citations?direction=in: one citer vs five cost the same
    SELECTs."""
    target = await make_paper(db, title="Cited target")
    one = await make_paper(db, title="Citer one")
    await make_citation(db, one, target)
    await db.flush()
    select_counter["selects"] = 0
    response = await client.get(
        f"/api/v1/papers/{target.id}/citations", params={"direction": "in", "limit": 1}
    )
    assert len(response.json()["items"]) == 1
    selects_one = select_counter["selects"]

    others = [await make_paper(db, title=f"Citer {i}") for i in range(4)]
    for other in others:
        await make_citation(db, other, target)
    await db.flush()
    select_counter["selects"] = 0
    response = await client.get(
        f"/api/v1/papers/{target.id}/citations", params={"direction": "in", "limit": 5}
    )
    assert len(response.json()["items"]) == 5
    selects_five = select_counter["selects"]
    assert selects_one == selects_five
