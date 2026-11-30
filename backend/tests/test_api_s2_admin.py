"""T22: the admin routes implemented for real — taxonomy/prompt versioning with stale marking,
models per task, bulk reprocess + estimate, usage aggregation, and the queue overview's
``estimated_cost_usd``.

All tests run against the per-worktree Postgres inside a rolled-back transaction.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.admin.models import litellm_knows_price
from paperz.admin.staleness import parse_prompt_version
from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import (
    ClassificationSource,
    LlmTask,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    UserRole,
)
from paperz.contracts.llm import DEFAULT_EMBED_MODEL, DEFAULT_LLM_MODEL
from paperz.contracts.pipeline import StepName
from paperz.models.analysis import (
    CitationClassification,
    PaperClassification,
    PaperType,
    Summary,
)
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.schemas.admin import (
    CitationTypeListResponse,
    LlmModelsOut,
    PaperTypeListResponse,
    PromptTemplateListResponse,
    PromptVersionListResponse,
    ReprocessEstimate,
    UsageResponse,
)
from paperz.schemas.queue import QueueOverview
from tests.test_api_s2_support import (
    make_citation,
    make_citation_classification,
    make_citation_type,
    make_classification,
    make_llm_usage,
    make_paper,
    make_paper_type,
    make_prompt,
    make_queue_item,
    make_summary,
)
from tests.test_api_support import TEST_USER  # fixture re-export
from tests.test_api_support import api_app as api_app
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
async def _clear_t17_seeded_taxonomy(db: AsyncSession) -> None:
    """T17's migration 0008 seeds version-1 active rows into ``paper_types`` / ``citation_types``
    / ``prompt_templates``. These tests create their own taxonomy rows with the same keys, so each
    test starts from empty tables (the outer transaction rolls the delete back)."""
    for table in ("prompt_templates", "citation_types", "paper_types"):
        await db.execute(text(f"DELETE FROM {table}"))


@pytest.fixture
def member(api_app: FastAPI) -> Iterator[None]:
    """A non-admin authenticated caller, for the ``AdminUser`` 403 tests."""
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


# --------------------------------------------------------------------- taxonomy versioning + stale
# ---------------------------------------------------------------------------


async def test_paper_type_put_versions_and_stale_marking(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    paper_id = paper.id
    method = await make_paper_type(db, "method", version=1, active=True)
    await make_classification(db, paper, method, paper_type_version=1)
    await make_summary(db, paper, method, paper_type_version=1, prompt_version="v1")
    human_paper = await make_paper(db, title="Human")
    human_paper_id = human_paper.id
    await make_classification(
        db, human_paper, method, source=ClassificationSource.HUMAN, paper_type_version=1
    )

    # list: one active row
    response = await client.get("/api/v1/admin/taxonomy/paper-types")
    listing = PaperTypeListResponse.model_validate(response.json())
    assert [t.key for t in listing.items] == ["method"]
    assert listing.items[0].version == 1 and listing.items[0].active is True

    # PUT creates version 2, copies unspecified fields, activates it, marks llm outputs stale
    response = await client.put(
        "/api/v1/admin/taxonomy/paper-types/method", json={"description": "A new method."}
    )
    assert response.status_code == 200
    out = response.json()
    assert out["version"] == 2 and out["active"] is True
    assert out["description"] == "A new method."
    assert out["name"] == "Method"  # copied from version 1
    assert out["summary_schema"]["properties"]["problem"]["title"] == "Problem"

    db.expire_all()  # the route ran bulk UPDATEs through the same session: reload from the DB
    rows = (
        (
            await db.execute(
                select(PaperType).where(PaperType.key == "method").order_by(PaperType.version)
            )
        )
        .scalars()
        .all()
    )
    assert [(r.version, r.active) for r in rows] == [(1, False), (2, True)]

    cls = (
        await db.execute(
            select(PaperClassification)
            .where(PaperClassification.paper_id == paper_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert cls.stale is True
    human = (
        await db.execute(
            select(PaperClassification)
            .where(PaperClassification.paper_id == human_paper_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert human.stale is False  # human rows are never marked stale
    summ = (
        await db.execute(
            select(Summary)
            .where(Summary.paper_id == paper_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert summ.stale is True

    # list shows only the active version
    listing = PaperTypeListResponse.model_validate(
        (await client.get("/api/v1/admin/taxonomy/paper-types")).json()
    )
    assert [t.version for t in listing.items] == [2]

    # activate version 1 again (rollback): stale flags are recomputed back
    response = await client.post(
        "/api/v1/admin/taxonomy/paper-types/method/activate", json={"version": 1}
    )
    assert response.status_code == 200 and response.json()["version"] == 1
    await db.refresh(cls)
    assert cls.stale is False

    # unknown key / version -> 404
    assert (
        await client.post("/api/v1/admin/taxonomy/paper-types/nope/activate", json={"version": 1})
    ).status_code == 404
    assert (
        await client.post(
            "/api/v1/admin/taxonomy/paper-types/method/activate", json={"version": 99}
        )
    ).status_code == 404


async def test_paper_type_put_new_key_starts_at_version_1(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.put(
        "/api/v1/admin/taxonomy/paper-types/custom",
        json={"name": "Custom", "description": "d"},
    )
    assert response.status_code == 200
    assert response.json()["version"] == 1
    assert response.json()["key"] == "custom"


async def test_citation_type_put_marks_citation_classifications_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    citing = await make_paper(db, title="Citing")
    cited = await make_paper(db, title="Cited")
    edge = await make_citation(db, citing, cited)
    edge_id = edge.id
    uses_method = await make_citation_type(db, "uses_method", version=1)
    await make_citation_classification(db, edge, uses_method, citation_type_version=1)

    response = await client.get("/api/v1/admin/taxonomy/citation-types")
    listing = CitationTypeListResponse.model_validate(response.json())
    assert [t.key for t in listing.items] == ["uses_method"] and listing.items[0].version == 1

    response = await client.put(
        "/api/v1/admin/taxonomy/citation-types/uses_method", json={"prompt_hint": "new hint"}
    )
    assert response.status_code == 200 and response.json()["version"] == 2
    assert response.json()["prompt_hint"] == "new hint"
    assert response.json()["name"] == "Uses Method"  # copied

    row = (
        await db.execute(
            select(CitationClassification)
            .where(CitationClassification.citation_id == edge_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.stale is True


# --------------------------------------------------------------------------- prompts
# ---------------------------------------------------------------------------


async def test_prompt_versioning_and_stale(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    paper_id = paper.id
    method = await make_paper_type(db, "method")
    await make_summary(db, paper, method, prompt_version="v1", paper_type_version=1)
    await make_prompt(db, LlmTask.SUMMARIZE, version=1, active=True)

    response = await client.get("/api/v1/admin/prompts")
    listing = PromptTemplateListResponse.model_validate(response.json())
    assert [t.task for t in listing.items] == [LlmTask.SUMMARIZE]
    assert listing.items[0].version == 1 and listing.items[0].active is True

    # PUT creates version 2 and marks outputs written with v1 stale
    response = await client.put(
        "/api/v1/admin/prompts/summarize", json={"system": "new system", "user": "new user"}
    )
    assert response.status_code == 200
    out = response.json()
    assert out["version"] == 2 and out["system"] == "new system" and out["active"] is True
    summ = (
        await db.execute(
            select(Summary)
            .where(Summary.paper_id == paper_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert summ.stale is True

    # versions list, newest first
    response = await client.get("/api/v1/admin/prompts/summarize/versions")
    versions = PromptVersionListResponse.model_validate(response.json())
    assert [t.version for t in versions.items] == [2, 1]
    assert versions.items[0].active is True and versions.items[1].active is False

    # activate v1 -> not stale anymore
    response = await client.post("/api/v1/admin/prompts/summarize/activate", json={"version": 1})
    assert response.status_code == 200 and response.json()["version"] == 1
    await db.refresh(summ)
    assert summ.stale is False

    # embed has no template; invalid task -> 422
    assert (await client.get("/api/v1/admin/prompts/embed/versions")).status_code == 404
    assert (await client.get("/api/v1/admin/prompts/chat/versions")).status_code == 422
    assert (
        await client.post("/api/v1/admin/prompts/summarize/activate", json={"version": 42})
    ).status_code == 404


async def test_put_prompt_new_task_starts_at_version_1(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.put(
        "/api/v1/admin/prompts/classify_type", json={"system": "s", "user": "u"}
    )
    assert response.status_code == 200 and response.json()["version"] == 1


# --------------------------------------------------------------------------- models per task
# ---------------------------------------------------------------------------


async def test_models_get_defaults_and_put(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    response = await client.get("/api/v1/admin/models")
    assert response.status_code == 200
    models = LlmModelsOut.model_validate(response.json())
    # migration 0007 seeds llm.models with the sprint-2 defaults
    assert models.models[LlmTask.EMBED] == DEFAULT_EMBED_MODEL
    assert all(v == DEFAULT_LLM_MODEL for k, v in models.models.items() if k is not LlmTask.EMBED)

    response = await client.put(
        "/api/v1/admin/models/summarize", json={"model": "mistral/mistral-small"}
    )
    assert response.status_code == 200
    out = response.json()
    assert out["task"] == "summarize" and out["model"] == "mistral/mistral-small"
    assert out["warning"] is None  # paperz.llm (T16) is not importable yet: no warning

    models = LlmModelsOut.model_validate((await client.get("/api/v1/admin/models")).json())
    assert models.models[LlmTask.SUMMARIZE] == "mistral/mistral-small"
    assert models.models[LlmTask.CLASSIFY_TYPE] == DEFAULT_LLM_MODEL

    assert (await client.put("/api/v1/admin/models/nope", json={"model": "x"})).status_code == 422


def test_litellm_knows_price(monkeypatch: pytest.MonkeyPatch) -> None:
    import litellm

    monkeypatch.setattr(
        litellm, "model_cost", {"mistral/mistral-large-4": {"input_cost_per_token": 0.7e-6}}
    )
    assert litellm_knows_price("mistral/mistral-large-4") is True
    assert litellm_knows_price("unknown/model") is False


def test_parse_prompt_version() -> None:
    assert parse_prompt_version("v3") == 3
    assert parse_prompt_version("3;paper_types=method@2") == 3
    assert parse_prompt_version(None) is None
    assert parse_prompt_version("no-int") is None


# --------------------------------------------------------------------- bulk reprocess + estimate
# ---------------------------------------------------------------------------


async def _reprocess_fixture(db: AsyncSession) -> tuple[Paper, Paper, Paper]:
    with_pdf = await make_paper(db, title="With PDF", pdf_status=PdfStatus.FOUND)
    stale_paper = await make_paper(db, title="Stale", pdf_status=PdfStatus.FOUND)
    needs_pdf = await make_paper(
        db, title="Needs PDF", status=PaperStatus.NEEDS_PDF, pdf_status=PdfStatus.NOT_FOUND
    )
    method = await make_paper_type(db, "method")
    await make_classification(db, stale_paper, method, stale=True)
    await make_summary(db, stale_paper, method, stale=True)
    return with_pdf, stale_paper, needs_pdf


async def test_reprocess_estimate_fallback_constant_without_usage(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    await _reprocess_fixture(db)
    response = await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "all"})
    assert response.status_code == 200
    estimate = ReprocessEstimate.model_validate(response.json())
    assert estimate.papers == 2  # needs_pdf excluded
    assert estimate.estimated_cost_usd == pytest.approx(2 * 0.10)
    assert "fallback" in estimate.basis


async def test_reprocess_estimate_uses_median_cost_from_llm_usage(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    with_pdf, stale_paper, _ = await _reprocess_fixture(db)
    # two analyzed papers: costs 0.10 and 0.30 -> median 0.20; a third paper's rows do not matter
    await make_llm_usage(db, paper_id=with_pdf.id, cost_usd=0.10, task=LlmTask.SUMMARIZE)
    await make_llm_usage(db, paper_id=stale_paper.id, cost_usd=0.30, task=LlmTask.CLASSIFY_TYPE)
    await make_llm_usage(db, paper_id=stale_paper.id, cost_usd=0.0, task=LlmTask.EMBED, cached=True)
    response = await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "all"})
    estimate = ReprocessEstimate.model_validate(response.json())
    assert estimate.papers == 2
    # per-paper totals: 0.10 and 0.30 -> median 0.20
    assert estimate.estimated_cost_usd == pytest.approx(2 * 0.20)
    assert "median cost per analyzed paper" in estimate.basis and "n=2" in estimate.basis

    # stale filter matches only the stale paper
    estimate = ReprocessEstimate.model_validate(
        (await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "stale"})).json()
    )
    assert estimate.papers == 1
    # never_analyzed matches the paper with a PDF and no analysis output
    estimate = ReprocessEstimate.model_validate(
        (
            await client.post("/api/v1/admin/reprocess/estimate", json={"filter": "never_analyzed"})
        ).json()
    )
    assert estimate.papers == 1


async def test_bulk_reprocess_enqueues_reprocess_items(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    with_pdf, stale_paper, needs_pdf = await _reprocess_fixture(db)
    busy = await make_paper(db, title="Busy", pdf_status=PdfStatus.FOUND)
    await make_queue_item(db, busy, state=QueueItemState.RUNNING)

    response = await client.post(
        "/api/v1/admin/reprocess", json={"filter": "all", "steps": ["analyze"]}
    )
    assert response.status_code == 200
    # U2: with steps exactly ["analyze"] the parked needs_pdf paper is included (the analyze
    # step classifies it from the abstract); only the busy paper (open item) is skipped.
    assert response.json()["enqueued"] == 3
    assert response.json()["filter"] == "all"

    items = (
        (await db.execute(select(QueueItem).where(QueueItem.kind == QueueItemKind.REPROCESS)))
        .scalars()
        .all()
    )
    assert {i.paper_id for i in items} == {with_pdf.id, stale_paper.id, needs_pdf.id}
    for item in items:
        assert item.priority == 80
        assert item.steps == [StepName.ANALYZE]
        assert item.start_step is StepName.ANALYZE
        assert item.enqueued_by == TEST_USER.id

    # Without a steps subset (all steps) the parked paper stays excluded.
    await db.execute(delete(QueueItem).where(QueueItem.kind == QueueItemKind.REPROCESS))
    await db.flush()
    response = await client.post("/api/v1/admin/reprocess", json={"filter": "all"})
    assert response.json()["enqueued"] == 2  # busy (open item) and needs_pdf skipped
    assert (
        await db.execute(
            select(QueueItem).where(
                QueueItem.paper_id == needs_pdf.id, QueueItem.kind == QueueItemKind.REPROCESS
            )
        )
    ).scalar_one_or_none() is None

    assert (
        await client.post("/api/v1/admin/reprocess", json={"filter": "bogus"})
    ).status_code == 422


# --------------------------------------------------------------------------- usage aggregation
# ---------------------------------------------------------------------------


async def test_usage_aggregation_by_task_model_day(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    paper = await make_paper(db)
    day1 = datetime(2026, 11, 27, 10, 0, tzinfo=UTC)
    day2 = datetime(2026, 11, 28, 10, 0, tzinfo=UTC)
    await make_llm_usage(
        db,
        task=LlmTask.SUMMARIZE,
        model="m1",
        cost_usd=0.10,
        paper_id=paper.id,
        created_at=day1,
        input_tokens=100,
        output_tokens=10,
    )
    await make_llm_usage(
        db,
        task=LlmTask.SUMMARIZE,
        model="m2",
        cost_usd=0.20,
        created_at=day2,
        input_tokens=200,
        output_tokens=20,
        cached=True,
    )
    await make_llm_usage(
        db,
        task=LlmTask.EMBED,
        model="m1",
        cost_usd=None,
        created_at=day2,
        input_tokens=50,
        output_tokens=0,
    )

    response = await client.get("/api/v1/admin/usage", params={"group_by": "task"})
    usage = UsageResponse.model_validate(response.json())
    assert usage.group_by.value == "task"
    by_key = {b.key: b for b in usage.buckets}
    assert by_key["summarize"].calls == 2
    assert by_key["summarize"].input_tokens == 300
    assert by_key["summarize"].cost_usd == pytest.approx(0.30)
    assert by_key["embed"].cost_usd is None  # no known price
    assert usage.totals.calls == 3 and usage.totals.cost_usd == pytest.approx(0.30)
    assert "from" in response.json()  # serialized by alias

    usage = UsageResponse.model_validate(
        (await client.get("/api/v1/admin/usage", params={"group_by": "model"})).json()
    )
    assert {b.key for b in usage.buckets} == {"m1", "m2"}
    assert {b.key: b.calls for b in usage.buckets} == {"m1": 2, "m2": 1}

    usage = UsageResponse.model_validate(
        (await client.get("/api/v1/admin/usage", params={"group_by": "day"})).json()
    )
    assert {b.key: b.calls for b in usage.buckets} == {"2026-11-27": 1, "2026-11-28": 2}

    # from/to bounds (from inclusive, to exclusive)
    usage = UsageResponse.model_validate(
        (
            await client.get(
                "/api/v1/admin/usage",
                params={
                    "group_by": "task",
                    "from": "2026-11-28T00:00:00Z",
                    "to": "2026-11-29T00:00:00Z",
                },
            )
        ).json()
    )
    assert {b.key for b in usage.buckets} == {"summarize", "embed"}
    assert usage.totals.calls == 2
    assert usage.from_ is not None

    assert (await client.get("/api/v1/admin/usage", params={"group_by": "week"})).status_code == 422


# --------------------------------------------------------------------- queue estimated_cost_usd
# ---------------------------------------------------------------------------


async def test_queue_overview_estimated_cost(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    # no llm_usage data -> null
    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    assert overview.estimated_cost_usd is None

    paper = await make_paper(db, pdf_status=PdfStatus.FOUND)
    await make_queue_item(db, paper, state=QueueItemState.QUEUED, kind=QueueItemKind.PROCESS)
    analyzed = await make_paper(db, title="Analyzed")
    await make_llm_usage(db, paper_id=analyzed.id, cost_usd=0.40, task=LlmTask.SUMMARIZE)
    # observed OA rate: 1 of 2 papers that reached pdf search has a PDF -> 0.5
    await make_paper(
        db, title="No OA", status=PaperStatus.NEEDS_PDF, pdf_status=PdfStatus.NOT_FOUND
    )

    overview = QueueOverview.model_validate((await client.get("/api/v1/queue")).json())
    # pending=1 x OA rate (2 of 3 papers that reached pdf search have a PDF) x median 0.40
    assert overview.estimated_cost_usd == pytest.approx(1 * (2 / 3) * 0.40)


# --------------------------------------------------------------------------- authz
# ---------------------------------------------------------------------------


async def test_admin_routes_reject_members_and_anonymous(
    client: httpx.AsyncClient, member: None, db: AsyncSession
) -> None:
    for method, path, body in [
        ("get", "/api/v1/admin/taxonomy/paper-types", None),
        ("put", "/api/v1/admin/taxonomy/paper-types/method", {"description": "x"}),
        ("get", "/api/v1/admin/prompts", None),
        ("get", "/api/v1/admin/models", None),
        ("put", "/api/v1/admin/models/summarize", {"model": "m"}),
        ("post", "/api/v1/admin/reprocess", {"filter": "all"}),
        ("post", "/api/v1/admin/reprocess/estimate", {"filter": "all"}),
        ("get", "/api/v1/admin/usage", None),
    ]:
        response = await client.request(method, path, json=body)
        assert response.status_code == 403, f"{method} {path}"


async def test_admin_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/usage")).status_code == 401
    assert (await client.post("/api/v1/admin/reprocess", json={"filter": "all"})).status_code == 401
