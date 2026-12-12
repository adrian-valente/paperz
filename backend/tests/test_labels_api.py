"""Labels API tests: the labels routes implemented on top of :mod:`paperz.labels.service`, the label
parts of :mod:`paperz.api.papers` (``PaperDetail.labels``, the ``GET /papers`` label/pool/type
filters, the label chips, the reprocess ``substeps`` passthrough) and the labelling backfill.

Same fixtures as ``test_api_labels_contract_stubs.py`` (the app's lifespan needs the per-worktree
Postgres; the ``db`` fixture is the savepoint-wrapped session the routes also use).
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.auth.deps import current_user
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    UserRole,
)
from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.contracts.pipeline import Priority, StepName
from paperz.models.analysis import PaperClassification, PaperType
from paperz.models.labels import Label, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

POOL_ID = UUID("10000000-0000-4000-8000-000000000001")
LABEL_ID = UUID("20000000-0000-4000-8000-000000000002")
PAPER_ID = UUID("30000000-0000-4000-8000-000000000003")

LONG_ABSTRACT = "x" * 150


# --------------------------------------------------------------------------- helpers
# ---------------------------------------------------------------------------


async def make_paper(db: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    kwargs.setdefault("status", PaperStatus.READY)
    kwargs.setdefault("in_library", True)
    kwargs.setdefault("pdf_status", PdfStatus.FOUND)
    paper = Paper(title=title, **kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def make_pool(db: AsyncSession, name: str = "Topics", **kwargs: Any) -> LabelPool:
    pool = LabelPool(name=name, **kwargs)
    db.add(pool)
    await db.flush()
    return pool


async def make_label(db: AsyncSession, pool: LabelPool, name: str, **kwargs: Any) -> Label:
    kwargs.setdefault("created_by", LabelCreatedBy.LLM)
    label = Label(pool_id=pool.id, name=name, **kwargs)
    db.add(label)
    await db.flush()
    return label


async def make_paper_label(
    db: AsyncSession,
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
    db.add(row)
    await db.flush()
    return row


async def make_paper_type(db: AsyncSession, key: str) -> PaperType:
    row = PaperType(
        key=key,
        name=key.title(),
        description=f"{key} paper",
        summary_schema={"type": "object", "properties": {}},
        summary_instructions=f"Summarize as a {key} paper.",
        secondary_fields=[],
        version=1,
        active=True,
    )
    db.add(row)
    await db.flush()
    return row


@pytest.fixture
def member(api_app: FastAPI) -> Any:
    member_user = AuthenticatedUser(
        id=uuid.uuid4(),
        email="grace@example.com",
        name="Grace Hopper",
        role=UserRole.MEMBER,
        via="token",
    )
    api_app.dependency_overrides[current_user] = lambda: member_user
    yield
    api_app.dependency_overrides.pop(current_user, None)


# --------------------------------------------------------------------------- pools
# ---------------------------------------------------------------------------


async def test_pool_crud_round_trip(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    # Migration 0015 seeds a "My labels" pool into the migrated test database; drop it inside
    # this test's rolled-back transaction so the exact-list assertions below stay meaningful.
    await db.execute(delete(LabelPool).where(LabelPool.name == "My labels"))
    await db.flush()
    response = await client.get("/api/v1/label-pools")
    assert response.status_code == 200
    assert response.json()["items"] == []

    response = await client.post(
        "/api/v1/label-pools",
        json={"name": "Topics", "description": "d", "guidance": "g", "max_labels_per_paper": 4},
    )
    assert response.status_code == 200
    pool = response.json()
    assert pool["version"] == 1 and pool["label_count"] == 0 and pool["max_labels_per_paper"] == 4
    pool_id = pool["id"]

    # duplicate name (case-insensitive) -> 409
    response = await client.post("/api/v1/label-pools", json={"name": "TOPICS"})
    assert response.status_code == 409

    # description change bumps the version and marks labellings stale
    paper = await make_paper(db)
    db.add(
        PaperPoolLabeling(
            paper_id=paper.id,
            pool_id=UUID(pool_id),
            pool_version=1,
            prompt_version="label_paper@v1",
        )
    )
    await db.flush()
    response = await client.patch(f"/api/v1/label-pools/{pool_id}", json={"description": "d2"})
    assert response.status_code == 200
    assert response.json()["version"] == 2
    labelling = (
        await db.execute(
            select(PaperPoolLabeling)
            .where(PaperPoolLabeling.paper_id == paper.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert labelling.stale is True

    # name-only change does not bump
    response = await client.patch(f"/api/v1/label-pools/{pool_id}", json={"name": "Renamed"})
    assert response.json()["version"] == 2 and response.json()["name"] == "Renamed"

    # list shows it; archive hides it unless asked
    response = await client.get("/api/v1/label-pools")
    assert [p["name"] for p in response.json()["items"]] == ["Renamed"]
    response = await client.post(f"/api/v1/label-pools/{pool_id}/archive")
    assert response.status_code == 200
    assert response.json()["archived_at"] is not None
    response = await client.get("/api/v1/label-pools")
    assert response.json()["items"] == []
    response = await client.get("/api/v1/label-pools", params={"include_archived": True})
    assert [p["name"] for p in response.json()["items"]] == ["Renamed"]

    # unknown pool -> 404 on every pool route
    for method, path, body in (
        ("patch", f"/api/v1/label-pools/{POOL_ID}", {"name": "x"}),
        ("post", f"/api/v1/label-pools/{POOL_ID}/archive", None),
        ("post", f"/api/v1/label-pools/{POOL_ID}/label-papers", {"estimate_only": True}),
        ("get", f"/api/v1/label-pools/{POOL_ID}/labels", None),
    ):
        response = await client.request(method, path, json=body)
        assert response.status_code == 404, f"{method} {path}: {response.status_code}"


async def test_pool_admin_routes_reject_members(client: httpx.AsyncClient, member: None) -> None:
    for method, path, body in (
        ("post", "/api/v1/label-pools", {"name": "x"}),
        ("patch", f"/api/v1/label-pools/{POOL_ID}", {"name": "x"}),
        ("post", f"/api/v1/label-pools/{POOL_ID}/archive", None),
    ):
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, f"{method} {path}: {response.status_code}"


# --------------------------------------------------------------------------- labels
# ---------------------------------------------------------------------------


async def test_label_create_list_recent_and_detail(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db)
    paper = await make_paper(db)
    base = datetime(2027, 1, 1, tzinfo=UTC)  # after now(): the feed ordering stays deterministic

    response = await client.post(
        "/api/v1/labels", json={"pool_id": str(pool.id), "name": "Diffusion"}
    )
    assert response.status_code == 200
    created = response.json()
    assert (
        created["created_by"] == "user" and created["aliases"] == [] and created["paper_count"] == 0
    )
    label_id = created["id"]

    # collision with a name and with an alias -> 409; unknown pool -> 404
    response = await client.post(
        "/api/v1/labels", json={"pool_id": str(pool.id), "name": "diffusion"}
    )
    assert response.status_code == 409
    response = await client.post("/api/v1/labels", json={"pool_id": str(POOL_ID), "name": "x"})
    assert response.status_code == 404

    llm_label = await make_label(db, pool, "GNN", created_from_paper_id=paper.id)
    llm_label.created_at = base + timedelta(seconds=5)
    await db.flush()

    # pool label list
    response = await client.get(f"/api/v1/label-pools/{pool.id}/labels")
    assert response.status_code == 200
    assert [i["name"] for i in response.json()["items"]] == ["Diffusion", "GNN"]
    gnn = response.json()["items"][1]
    assert gnn["created_by"] == "llm" and gnn["created_from_paper_id"] == str(paper.id)

    # recent feed: newest first, paginated
    response = await client.get("/api/v1/labels/recent", params={"limit": 1})
    assert [i["name"] for i in response.json()["items"]] == ["GNN"]
    assert response.json()["next_cursor"] == "1"
    response = await client.get(
        "/api/v1/labels/recent", params={"limit": 1, "cursor": response.json()["next_cursor"]}
    )
    assert [i["name"] for i in response.json()["items"]] == ["Diffusion"]
    assert response.json()["next_cursor"] is None

    # detail with papers
    await make_paper_label(db, paper, llm_label, confidence=0.88, rationale="fits")
    human_label = await db.get(Label, UUID(label_id))
    assert human_label is not None
    await make_paper_label(db, paper, human_label, source=PaperLabelSource.HUMAN)
    response = await client.get(f"/api/v1/labels/{llm_label.id}")
    assert response.status_code == 200
    detail = response.json()
    assert detail["label"]["id"] == str(llm_label.id)
    assert detail["label"]["paper_count"] == 1
    assert len(detail["papers"]) == 1
    assert detail["papers"][0]["paper"]["id"] == str(paper.id)
    assert detail["papers"][0]["source"] == "llm"
    assert detail["papers"][0]["confidence"] == 0.88
    assert detail["papers"][0]["rationale"] == "fits"

    response = await client.get(f"/api/v1/labels/{LABEL_ID}")
    assert response.status_code == 404
    response = await client.get("/api/v1/labels/recent", params={"cursor": "bogus"})
    assert response.status_code == 422


async def test_label_rename_and_merge_via_api(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db)
    x = await make_label(db, pool, "X label")
    y = await make_label(db, pool, "Y label")
    paper = await make_paper(db)
    await make_paper_label(db, paper, x, confidence=0.9)
    db.add(ReviewPage(label_id=x.id, content_md="# X page"))
    await db.flush()

    # rename: old name becomes an alias
    response = await client.patch(f"/api/v1/labels/{x.id}", json={"name": "X renamed"})
    assert response.status_code == 200
    assert response.json()["name"] == "X renamed"
    assert response.json()["aliases"] == ["X label"]
    response = await client.patch(f"/api/v1/labels/{x.id}", json={"name": "Y label"})
    assert response.status_code == 409

    # merge X into Y
    response = await client.post(f"/api/v1/labels/{x.id}/merge", json={"into": str(y.id)})
    assert response.status_code == 200
    merged = response.json()
    assert merged["id"] == str(y.id)
    assert "X renamed" in merged["aliases"] and "X label" in merged["aliases"]
    assert merged["paper_count"] == 1
    row = (
        await db.execute(
            select(PaperLabel)
            .where(PaperLabel.paper_id == paper.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert str(row.label_id) == str(y.id)
    x_row = await db.get(Label, x.id)
    await db.refresh(x_row)
    assert x_row is not None and str(x_row.merged_into) == str(y.id)
    # the review page: Y had none, so it inherits X's page content via the merge revision,
    # flagged for a full rebuild on its next manual update
    y_page = await db.get(ReviewPage, y.id)
    await db.refresh(y_page)
    assert y_page is not None and y_page.needs_full_rebuild is True
    assert y_page.content_md == "# X page"
    revisions = (
        (await db.execute(select(ReviewPageRevision).where(ReviewPageRevision.label_id == y.id)))
        .scalars()
        .all()
    )
    assert len(revisions) == 1
    assert revisions[0].content_md == "# X page"
    assert revisions[0].trigger == "merge" and revisions[0].author == "user"

    # merge errors
    response = await client.post(f"/api/v1/labels/{y.id}/merge", json={"into": str(y.id)})
    assert response.status_code == 422
    other_pool = await make_pool(db, name="Other")
    foreign = await make_label(db, other_pool, "F")
    response = await client.post(f"/api/v1/labels/{y.id}/merge", json={"into": str(foreign.id)})
    assert response.status_code == 409
    response = await client.post(f"/api/v1/labels/{x.id}/merge", json={"into": str(y.id)})
    assert response.status_code == 409  # X is already merged
    response = await client.post(f"/api/v1/labels/{y.id}/merge", json={"into": str(x.id)})
    assert response.status_code == 404  # target is merged itself
    response = await client.post(f"/api/v1/labels/{y.id}/merge", json={"into": str(LABEL_ID)})
    assert response.status_code == 404


# --------------------------------------------------------------------------- paper labels
# ---------------------------------------------------------------------------


async def test_paper_label_add_and_remove_via_api(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db)
    label = await make_label(db, pool, "L")
    paper = await make_paper(db)

    response = await client.post(
        f"/api/v1/papers/{paper.id}/labels", json={"label_id": str(label.id)}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "human" and body["rejected"] is False
    assert body["label_id"] == str(label.id) and body["pool_name"] == "Topics"

    # adding again -> 409
    response = await client.post(
        f"/api/v1/papers/{paper.id}/labels", json={"label_id": str(label.id)}
    )
    assert response.status_code == 409

    # create-and-add
    response = await client.post(
        f"/api/v1/papers/{paper.id}/labels",
        json={"pool_id": str(pool.id), "name": "Brand new", "description": "d"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Brand new"
    assert response.json()["source"] == "human"

    # 404s
    response = await client.post(
        f"/api/v1/papers/{PAPER_ID}/labels", json={"label_id": str(label.id)}
    )
    assert response.status_code == 404
    response = await client.post(
        f"/api/v1/papers/{paper.id}/labels", json={"label_id": str(LABEL_ID)}
    )
    assert response.status_code == 404

    # remove: llm row absent -> human row deleted (204)
    response = await client.delete(f"/api/v1/papers/{paper.id}/labels/{label.id}")
    assert response.status_code == 204
    rows = (
        (
            await db.execute(
                select(PaperLabel)
                .where(PaperLabel.paper_id == paper.id, PaperLabel.label_id == label.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert rows == []

    # remove with an llm row present -> rejected marker, suggestion kept
    await make_paper_label(db, paper, label, confidence=0.77, rationale="why")
    response = await client.delete(f"/api/v1/papers/{paper.id}/labels/{label.id}")
    assert response.status_code == 204
    rows_by_source = {
        r.source: r
        for r in (
            await db.execute(
                select(PaperLabel)
                .where(PaperLabel.paper_id == paper.id, PaperLabel.label_id == label.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    }
    assert rows_by_source[PaperLabelSource.LLM].rejected is False
    assert rows_by_source[PaperLabelSource.HUMAN].rejected is True

    # re-add flips the rejected row back
    response = await client.post(
        f"/api/v1/papers/{paper.id}/labels", json={"label_id": str(label.id)}
    )
    assert response.status_code == 200
    assert response.json()["rejected"] is False

    response = await client.delete(f"/api/v1/papers/{PAPER_ID}/labels/{label.id}")
    assert response.status_code == 404
    response = await client.delete(f"/api/v1/papers/{paper.id}/labels/{LABEL_ID}")
    assert response.status_code == 404

    # PaperDetail.labels: grouped by pool, removed-with-suggestion
    response = await client.get(f"/api/v1/papers/{paper.id}")
    assert response.status_code == 200
    groups = response.json()["labels"]
    assert len(groups) == 1 and groups[0]["pool_id"] == str(pool.id)
    by_name = {lab["name"]: lab for lab in groups[0]["labels"]}
    assert by_name["L"]["source"] == "human" and by_name["L"]["rejected"] is False
    assert by_name["Brand new"]["source"] == "human"


async def test_paper_detail_labels_shows_removed_with_suggestion(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db)
    label = await make_label(db, pool, "L")
    paper = await make_paper(db)
    await make_paper_label(
        db,
        paper,
        label,
        confidence=0.6,
        rationale="sug",
        prompt_version="label_paper@v1|basis=abstract",
    )
    await make_paper_label(db, paper, label, source=PaperLabelSource.HUMAN, rejected=True)
    response = await client.get(f"/api/v1/papers/{paper.id}")
    groups = response.json()["labels"]
    entry = groups[0]["labels"][0]
    assert entry["rejected"] is True
    assert entry["source"] == "llm"  # the stored suggestion
    assert entry["confidence"] == 0.6
    assert entry["rationale"] == "sug"
    assert entry["basis"] == "abstract"


# ------------------------------------------------------------- library filters and chips
# ---------------------------------------------------------------------------


async def test_papers_list_filters_and_chips(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db, name="P1")
    other_pool = await make_pool(db, name="P2")
    la = await make_label(db, pool, "la")
    lb = await make_label(db, other_pool, "lb")
    merged = await make_label(db, pool, "merged")
    merged.merged_into = la.id
    method = await make_paper_type(db, "mtype")
    review = await make_paper_type(db, "rtype")

    p1 = await make_paper(db, title="alpha one")
    p2 = await make_paper(db, title="beta two")
    p3 = await make_paper(db, title="gamma three")
    p4 = await make_paper(db, title="delta four")
    await make_paper_label(db, p1, la)
    await make_paper_label(db, p2, merged)  # via a label merged into la
    await make_paper_label(db, p3, lb)
    await make_paper_label(db, p3, la)
    await make_paper_label(db, p4, la)
    await make_paper_label(db, p4, la, source=PaperLabelSource.HUMAN, rejected=True)
    db.add(
        PaperClassification(
            paper_id=p1.id,
            primary_type_id=method.id,
            source=ClassificationSource.LLM,
            confidence=0.9,
            paper_type_version=1,
        )
    )
    db.add(
        PaperClassification(
            paper_id=p2.id,
            primary_type_id=method.id,
            source=ClassificationSource.LLM,
            confidence=0.9,
            paper_type_version=1,
        )
    )
    db.add(
        PaperClassification(
            paper_id=p2.id,
            primary_type_id=review.id,
            source=ClassificationSource.HUMAN,
            confidence=1.0,
            paper_type_version=1,
        )
    )
    db.add(
        PaperClassification(
            paper_id=p3.id,
            primary_type_id=method.id,
            source=ClassificationSource.LLM,
            confidence=0.9,
            paper_type_version=1,
        )
    )
    await db.flush()
    await db.refresh(merged)  # the UPDATE expired it

    def titles(response: httpx.Response) -> set[str]:
        return {i["title"] for i in response.json()["items"]}

    # no filters: everything, with chips
    response = await client.get("/api/v1/papers")
    assert response.status_code == 200
    assert titles(response) == {"alpha one", "beta two", "gamma three", "delta four"}
    chips = {i["title"]: {c["name"] for c in i["labels"]} for i in response.json()["items"]}
    assert chips["alpha one"] == {"la"}
    # p2 carries the merged label's own row (a labelling run racing a merge; a real merge
    # repoints rows): the chip shows the merge target, like the label filter below
    assert chips["beta two"] == {"la"}
    assert chips["gamma three"] == {"la", "lb"}
    assert chips["delta four"] == set()  # rejected

    # label_id filter: effective, includes labels merged into it
    response = await client.get("/api/v1/papers", params={"label_id": str(la.id)})
    assert titles(response) == {"alpha one", "beta two", "gamma three"}
    # pool filter
    response = await client.get("/api/v1/papers", params={"pool_id": str(pool.id)})
    assert titles(response) == {"alpha one", "beta two", "gamma three"}
    response = await client.get("/api/v1/papers", params={"pool_id": str(other_pool.id)})
    assert titles(response) == {"gamma three"}
    # type filter: human override wins (p2 is effectively `review`)
    response = await client.get("/api/v1/papers", params={"type": "mtype"})
    assert titles(response) == {"alpha one", "gamma three"}
    response = await client.get("/api/v1/papers", params={"type": "rtype"})
    assert titles(response) == {"beta two"}
    # combined with the text search and pagination
    response = await client.get("/api/v1/papers", params={"label_id": str(la.id), "q": "gamma"})
    assert titles(response) == {"gamma three"}
    response = await client.get("/api/v1/papers", params={"label_id": str(la.id), "limit": 2})
    assert len(response.json()["items"]) == 2
    assert response.json()["next_cursor"] is not None  # opaque (a keyset)
    response = await client.get(
        "/api/v1/papers",
        params={"label_id": str(la.id), "limit": 2, "cursor": response.json()["next_cursor"]},
    )
    assert len(response.json()["items"]) == 1
    # unknown ids simply match nothing
    response = await client.get("/api/v1/papers", params={"label_id": str(LABEL_ID)})
    assert response.status_code == 200 and response.json()["items"] == []


# --------------------------------------------------------------------------- reprocess substeps
# ---------------------------------------------------------------------------


async def test_reprocess_passthrough_substeps_to_analysis_substeps(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    response = await client.post(
        f"/api/v1/papers/{paper.id}/reprocess",
        json={"steps": ["analyze"], "substeps": ["label"]},
    )
    assert response.status_code == 200
    item = (
        await db.execute(
            select(QueueItem)
            .where(QueueItem.paper_id == paper.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert item.kind == QueueItemKind.REPROCESS
    assert item.priority == Priority.MANUAL_REPROCESS
    assert item.steps == [StepName.ANALYZE]
    assert item.analysis_substeps == [AnalysisSubstepName.LABEL]

    # a second reprocess while the item is open -> 409
    response = await client.post(
        f"/api/v1/papers/{paper.id}/reprocess", json={"substeps": ["label"]}
    )
    assert response.status_code == 409

    # unknown paper -> 404; invalid substep -> 422
    response = await client.post(
        f"/api/v1/papers/{PAPER_ID}/reprocess", json={"substeps": ["label"]}
    )
    assert response.status_code == 404
    response = await client.post(
        f"/api/v1/papers/{paper.id}/reprocess", json={"substeps": ["nope"]}
    )
    assert response.status_code == 422


# --------------------------------------------------------------------------- backfill route
# ---------------------------------------------------------------------------


async def test_label_pool_papers_estimate_then_enqueue(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    pool = await make_pool(db)
    p1 = await make_paper(db, title="p1")
    p2 = await make_paper(db, title="p2")
    await make_paper(
        db,
        title="parked",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract=LONG_ABSTRACT,
    )
    await make_paper(
        db,
        title="parked no abstract",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
        abstract="tiny",
    )
    db.add(
        LlmUsage(
            task=LlmTask.LABEL_PAPER,
            model="mistral-large-4",
            input_tokens=10,
            output_tokens=5,
            cost_usd=Decimal("0.01"),
            paper_id=p1.id,
        )
    )
    db.add(
        LlmUsage(
            task=LlmTask.LABEL_PAPER,
            model="mistral-large-4",
            input_tokens=10,
            output_tokens=5,
            cost_usd=Decimal("0.03"),
            paper_id=p2.id,
        )
    )
    await db.flush()

    response = await client.post(
        f"/api/v1/label-pools/{pool.id}/label-papers", json={"estimate_only": True}
    )
    assert response.status_code == 200
    estimate = response.json()
    assert estimate["estimate_only"] is True
    assert estimate["papers"] == 3  # two parsed + one parked with a usable abstract
    assert estimate["estimated_calls"] == 3
    assert estimate["estimated_cost_usd"] == pytest.approx(3 * 0.02)
    assert "label_paper" in estimate["basis"]
    assert estimate["enqueued"] is None
    assert (
        await db.execute(
            select(QueueItem)
            .where(QueueItem.paper_id == p1.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none() is None

    response = await client.post(
        f"/api/v1/label-pools/{pool.id}/label-papers", json={"estimate_only": False}
    )
    assert response.status_code == 200
    run = response.json()
    assert run["estimate_only"] is False
    assert run["papers"] == estimate["papers"]  # the estimate matches what is enqueued
    assert run["enqueued"] == 3
    items = (
        (await db.execute(select(QueueItem).execution_options(populate_existing=True)))
        .scalars()
        .all()
    )
    assert len(items) == 3
    for item in items:
        assert item.kind == QueueItemKind.REPROCESS
        assert item.steps == [StepName.ANALYZE]
        assert item.analysis_substeps == [AnalysisSubstepName.LABEL]
        assert item.priority == Priority.MANUAL_REPROCESS

    # a second run has nothing left to do (labellings still missing, but items are open -> skipped)
    response = await client.post(
        f"/api/v1/label-pools/{pool.id}/label-papers", json={"estimate_only": True}
    )
    assert response.json()["papers"] == 0
    assert response.json()["estimated_calls"] == 0

    # archived pool -> 409
    await client.post(f"/api/v1/label-pools/{pool.id}/archive")
    response = await client.post(
        f"/api/v1/label-pools/{pool.id}/label-papers", json={"estimate_only": True}
    )
    assert response.status_code == 409
