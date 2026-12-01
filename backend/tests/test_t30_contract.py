"""T30 (sprint 3): the API contract is pinned into the committed ``backend/openapi.json`` and
the new schemas are unit-tested (round-trips, validators, additive defaults).

Like ``test_api_s2_contract.py`` (T19), the OpenAPI checks run against the committed file, so
drift fails locally even before anything is committed. The route stubs themselves are exercised
in ``test_t30_stubs.py``.
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewAuthor,
    ReviewBuildMode,
    ReviewSchedule,
    ReviewTrigger,
)
from paperz.main import create_app
from paperz.schemas.analysis import ClassificationBasis, ReprocessRequest
from paperz.schemas.labels import (
    LabelCreate,
    LabelDetail,
    LabelListResponse,
    LabelMergeRequest,
    LabelOut,
    LabelPapersRequest,
    LabelPapersResponse,
    LabelPoolCreate,
    LabelPoolListResponse,
    LabelPoolOut,
    LabelPoolUpdate,
    LabelUpdate,
    PaperLabelAddRequest,
)
from paperz.schemas.papers import (
    LabeledPaperOut,
    PaperDetail,
    PaperLabelChip,
    PaperLabelOut,
    PaperLabelPoolOut,
    PaperListItem,
)
from paperz.schemas.reviews import (
    ReviewBuildRunOut,
    ReviewPageOut,
    ReviewPageSaveResponse,
    ReviewPageUpdate,
    ReviewRebuildRequest,
    ReviewRebuildResponse,
    ReviewRevisionListResponse,
    ReviewRevisionOut,
    ReviewRevisionSummary,
    ReviewStatusOut,
)

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.json"

POOL_ID = UUID("10000000-0000-4000-8000-000000000001")
LABEL_ID = UUID("20000000-0000-4000-8000-000000000002")
PAPER_ID = UUID("30000000-0000-4000-8000-000000000003")
REVISION_ID = UUID("40000000-0000-4000-8000-000000000004")
RUN_ID = UUID("50000000-0000-4000-8000-000000000005")
NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)

EXPECTED_T30_ENDPOINTS: set[tuple[str, str]] = {
    # pools
    ("/api/v1/label-pools", "get"),
    ("/api/v1/label-pools", "post"),
    ("/api/v1/label-pools/{pool_id}", "patch"),
    ("/api/v1/label-pools/{pool_id}/archive", "post"),
    ("/api/v1/label-pools/{pool_id}/label-papers", "post"),
    ("/api/v1/label-pools/{pool_id}/labels", "get"),
    # labels
    ("/api/v1/labels", "post"),
    ("/api/v1/labels/recent", "get"),
    ("/api/v1/labels/{label_id}", "get"),
    ("/api/v1/labels/{label_id}", "patch"),
    ("/api/v1/labels/{label_id}/merge", "post"),
    # paper labels
    ("/api/v1/papers/{paper_id}/labels", "post"),
    ("/api/v1/papers/{paper_id}/labels/{label_id}", "delete"),
    # review pages
    ("/api/v1/labels/{label_id}/review", "get"),
    ("/api/v1/labels/{label_id}/review", "put"),
    ("/api/v1/labels/{label_id}/review/revisions", "get"),
    ("/api/v1/labels/{label_id}/review/revisions/{revision_id}", "get"),
    ("/api/v1/labels/{label_id}/review/revisions/{revision_id}/restore", "post"),
    ("/api/v1/labels/{label_id}/review/rebuild", "post"),
    # review status / schedule
    ("/api/v1/reviews/status", "get"),
    ("/api/v1/reviews/schedule", "put"),
}

EXPECTED_T30_SCHEMAS = {
    # labels
    "LabelPoolOut",
    "LabelPoolListResponse",
    "LabelPoolCreate",
    "LabelPoolUpdate",
    "LabelOut",
    "LabelListResponse",
    "LabelDetail",
    "LabelCreate",
    "LabelUpdate",
    "LabelMergeRequest",
    "PaperLabelAddRequest",
    "LabelPapersRequest",
    "LabelPapersResponse",
    # paper-side label projections
    "PaperLabelChip",
    "PaperLabelOut",
    "PaperLabelPoolOut",
    "LabeledPaperOut",
    # reviews
    "ReviewPageOut",
    "ReviewPageUpdate",
    "ReviewPageSaveResponse",
    "ReviewRevisionSummary",
    "ReviewRevisionOut",
    "ReviewRevisionListResponse",
    "ReviewRebuildRequest",
    "ReviewRebuildResponse",
    "ReviewBuildRunOut",
    "ReviewStatusOut",
    # contract enums/schemas reused by the new models
    "ReviewSchedule",
    "LabelCreatedBy",
    "PaperLabelSource",
    "ReviewAuthor",
    "ReviewTrigger",
    "ReviewBuildMode",
    "ClassificationBasis",
    "AnalysisSubstepName",
}


def test_committed_openapi_contains_all_t30_endpoints() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    actual = {(path, method) for path, ops in schema["paths"].items() for method in ops}
    missing = EXPECTED_T30_ENDPOINTS - actual
    assert not missing, f"missing endpoints in openapi.json: {sorted(missing)}"


def test_committed_openapi_contains_t30_schemas() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    missing = EXPECTED_T30_SCHEMAS - set(schema["components"]["schemas"])
    assert not missing, f"missing schemas in openapi.json: {sorted(missing)}"


def test_committed_openapi_matches_the_app() -> None:
    """Drift check (equivalent to ``make openapi-check``, but works on an uncommitted tree)."""
    committed = json.loads(OPENAPI_PATH.read_text())
    assert create_app().openapi() == committed


def test_get_papers_declares_the_sprint3_filters() -> None:
    schema = create_app().openapi()
    params = {p["name"]: p for p in schema["paths"]["/api/v1/papers"]["get"]["parameters"]}
    for name in ("label_id", "pool_id", "type"):
        assert name in params, f"missing query parameter {name} on GET /papers"
        assert params[name]["in"] == "query"
        assert params[name].get("description"), f"{name} must be documented"


def test_t30_stub_routes_are_documented() -> None:
    """Every new route carries a summary and a description (the stubs' docstrings), so the
    generated TS client and the docs read well. The review routes are still T34 stubs, so their
    descriptions still document the 501 answer; the label routes are implemented by T33."""
    schema = create_app().openapi()
    review_endpoints = {
        (path, method)
        for path, method in EXPECTED_T30_ENDPOINTS
        if "/review" in path
        or path == "/api/v1/reviews/status"
        or path == "/api/v1/reviews/schedule"
    }
    for path, method in EXPECTED_T30_ENDPOINTS:
        op = schema["paths"][path][method]
        assert op.get("summary"), f"{method.upper()} {path} has no summary"
        assert op.get("description"), f"{method.upper()} {path} has no description"
        if (path, method) in review_endpoints:
            assert "501" in (op.get("description") or ""), (
                f"{method.upper()} {path} should document the 501 stub answer"
            )


# --------------------------------------------------------------------------- schema round-trips
# ---------------------------------------------------------------------------


def _pool_out() -> LabelPoolOut:
    return LabelPoolOut(
        id=POOL_ID,
        name="Topics",
        description="Research topics",
        guidance="Prefer existing labels",
        max_labels_per_paper=5,
        version=2,
        archived_at=None,
        label_count=7,
        created_at=NOW,
        updated_at=NOW,
    )


def _label_out() -> LabelOut:
    return LabelOut(
        id=LABEL_ID,
        pool_id=POOL_ID,
        name="diffusion models",
        description="Papers about diffusion",
        created_by=LabelCreatedBy.LLM,
        created_from_paper_id=PAPER_ID,
        merged_into=None,
        aliases=["diffusion"],
        paper_count=12,
        created_at=NOW,
        updated_at=NOW,
    )


def test_label_pool_schemas_round_trip() -> None:
    pool = _pool_out()
    assert LabelPoolOut.model_validate(pool.model_dump()) == pool
    assert LabelPoolListResponse(items=[pool]).items[0].name == "Topics"
    create = LabelPoolCreate(name="Organisms")
    assert create.max_labels_per_paper == 5  # DEFAULT_MAX_LABELS_PER_PAPER
    with pytest.raises(ValidationError):
        LabelPoolCreate(name="")
    with pytest.raises(ValidationError):
        LabelPoolCreate(name="x", max_labels_per_paper=0)
    update = LabelPoolUpdate.model_validate({})
    assert update.name is None and update.description is None
    # a full round trip of the update body keeps the omitted fields None
    assert LabelPoolUpdate.model_validate(update.model_dump()) == update


def test_label_schemas_round_trip() -> None:
    label = _label_out()
    assert LabelOut.model_validate(label.model_dump()) == label
    detail = LabelDetail(label=label, papers=[], next_cursor=None)
    assert LabelDetail.model_validate(detail.model_dump()) == detail
    assert LabelListResponse(items=[label]).items[0].paper_count == 12
    assert LabelCreate(pool_id=POOL_ID, name="new").name == "new"
    assert LabelUpdate.model_validate({"name": "renamed"}).name == "renamed"
    assert LabelMergeRequest(into=LABEL_ID).into == LABEL_ID


def test_paper_label_add_request_requires_exactly_one_of_label_id_or_pool_and_name() -> None:
    assert PaperLabelAddRequest(label_id=LABEL_ID).label_id == LABEL_ID
    ok = PaperLabelAddRequest(pool_id=POOL_ID, name="new label", description="d")
    assert ok.name == "new label"
    with pytest.raises(ValidationError):
        PaperLabelAddRequest()
    with pytest.raises(ValidationError):
        PaperLabelAddRequest(pool_id=POOL_ID)  # name missing
    with pytest.raises(ValidationError):
        PaperLabelAddRequest(label_id=LABEL_ID, pool_id=POOL_ID, name="x")  # both


def test_label_papers_backfill_schemas_round_trip() -> None:
    req = LabelPapersRequest()
    assert req.estimate_only is False
    estimate = LabelPapersResponse(
        estimate_only=True,
        papers=12,
        estimated_calls=12,
        estimated_cost_usd=0.06,
        basis="12 papers x 1 call x 0.005 USD median",
        enqueued=None,
    )
    assert LabelPapersResponse.model_validate(estimate.model_dump()) == estimate
    enqueued = LabelPapersResponse(estimate_only=False, papers=12, estimated_calls=0, enqueued=12)
    assert enqueued.enqueued == 12 and enqueued.estimated_cost_usd is None


def test_paper_side_label_schemas_round_trip() -> None:
    chip = PaperLabelChip(label_id=LABEL_ID, name="diffusion models", pool_id=POOL_ID)
    assert PaperLabelChip.model_validate(chip.model_dump()) == chip
    entry = PaperLabelOut(
        label_id=LABEL_ID,
        name="diffusion models",
        pool_id=POOL_ID,
        pool_name="Topics",
        source=PaperLabelSource.LLM,
        confidence=0.9,
        rationale="uses a diffusion objective",
        basis=ClassificationBasis.FULL_TEXT,
        rejected=False,
    )
    assert PaperLabelOut.model_validate(entry.model_dump()) == entry
    removed = PaperLabelOut(
        label_id=LABEL_ID,
        name="diffusion models",
        pool_id=POOL_ID,
        source=PaperLabelSource.HUMAN,
        rejected=True,
        confidence=0.9,
        rationale="LLM suggestion kept for re-add",
        basis=ClassificationBasis.ABSTRACT,
    )
    assert removed.rejected is True
    group = PaperLabelPoolOut(pool_id=POOL_ID, pool_name="Topics", labels=[entry, removed])
    assert PaperLabelPoolOut.model_validate(group.model_dump()) == group


def test_labeled_paper_out_round_trip() -> None:
    paper = PaperListItem(
        id=PAPER_ID,
        title="A paper",
        authors=[],
        year=2026,
        venue=None,
        citation_key="doe2026paper",
        status="ready",
        pdf_status="found",
        is_seed=True,
        min_depth=0,
        created_at=NOW,
    )
    out = LabeledPaperOut(
        paper=paper,
        source=PaperLabelSource.LLM,
        rejected=False,
        confidence=0.8,
        rationale="r",
        basis=ClassificationBasis.ABSTRACT,
    )
    assert LabeledPaperOut.model_validate(out.model_dump()) == out


def test_paper_list_item_and_detail_label_fields_default_additively() -> None:
    """The sprint-3 additions are optional with defaults, so sprint-1/2 constructions (T8b's
    ``_detail``, ``queue.service.list_item``) and older clients keep working until T33 fills
    them."""
    item = PaperListItem(
        id=PAPER_ID,
        title="t",
        authors=[],
        year=None,
        venue=None,
        citation_key=None,
        status="ready",
        pdf_status="found",
        is_seed=True,
        min_depth=0,
        created_at=NOW,
    )
    assert item.labels == []
    detail = PaperDetail(
        id=PAPER_ID,
        title="t",
        authors=[],
        year=None,
        venue=None,
        citation_key=None,
        ids={},
        is_seed=True,
        min_depth=0,
        status="ready",
        pdf_status="found",
        created_at=NOW,
        updated_at=NOW,
    )
    assert detail.labels == []


def test_reprocess_request_substeps() -> None:
    assert ReprocessRequest().substeps is None
    req = ReprocessRequest(steps=["analyze"], substeps=["label"])
    assert req.substeps == [AnalysisSubstepName.LABEL]
    assert ReprocessRequest.model_validate(req.model_dump()) == req
    with pytest.raises(ValidationError):
        ReprocessRequest(substeps=["nope"])


def test_review_page_schemas_round_trip() -> None:
    page = ReviewPageOut(
        label_id=LABEL_ID,
        content_md="# Review\n\nSee [@doe2026paper].",
        updated_at=NOW,
        updated_by=ReviewAuthor.LLM,
        updated_by_user_id=None,
        updated_by_model="mistral-large-4",
        last_built_at=NOW,
        built_through=NOW,
        last_full_build_at=NOW,
        papers_at_full_build=10,
        needs_full_rebuild=False,
        pending_papers=3,
    )
    assert ReviewPageOut.model_validate(page.model_dump()) == page
    update = ReviewPageUpdate(content_md="# Edit", base_updated_at=NOW)
    assert ReviewPageUpdate.model_validate(update.model_dump()) == update
    with pytest.raises(ValidationError):
        ReviewPageUpdate(content_md="")


def test_review_revision_schemas_round_trip() -> None:
    summary = ReviewRevisionSummary(
        id=REVISION_ID,
        label_id=LABEL_ID,
        author=ReviewAuthor.USER,
        user_id=UUID("60000000-0000-4000-8000-000000000006"),
        trigger=ReviewTrigger.EDIT,
        model=None,
        created_at=NOW,
    )
    assert ReviewRevisionSummary.model_validate(summary.model_dump()) == summary
    revision = ReviewRevisionOut(**summary.model_dump(), content_md="# old")
    assert ReviewRevisionOut.model_validate(revision.model_dump()).content_md == "# old"
    listing = ReviewRevisionListResponse(items=[summary], next_cursor="50")
    assert listing.next_cursor == "50"
    page = ReviewPageOut(
        label_id=LABEL_ID,
        content_md="x",
        updated_at=NOW,
        updated_by=ReviewAuthor.USER,
        updated_by_user_id=summary.user_id,
    )
    save = ReviewPageSaveResponse(revision=revision, page=page, overwrote_newer=True)
    assert ReviewPageSaveResponse.model_validate(save.model_dump()).overwrote_newer is True


def test_review_rebuild_and_status_schemas_round_trip() -> None:
    req = ReviewRebuildRequest()
    assert req.mode is ReviewBuildMode.INCREMENTAL and req.estimate_only is False
    estimate = ReviewRebuildResponse(
        estimate_only=True,
        mode=ReviewBuildMode.FULL,
        papers=42,
        estimated_calls=4,
        estimated_cost_usd=0.2,
        basis="42 papers, 3 clusters",
        run_id=None,
    )
    assert ReviewRebuildResponse.model_validate(estimate.model_dump()) == estimate
    started = ReviewRebuildResponse(
        estimate_only=False, mode=ReviewBuildMode.INCREMENTAL, run_id=RUN_ID
    )
    assert started.run_id == RUN_ID and started.papers is None
    run = ReviewBuildRunOut(
        id=RUN_ID,
        trigger=ReviewTrigger.NIGHTLY,
        started_at=NOW,
        finished_at=NOW,
        labels_built=3,
        labels_failed=0,
        cost_usd=0.2,
        error=None,
    )
    status = ReviewStatusOut(
        schedule=ReviewSchedule(),
        last_run=run,
        next_run_at=NOW,
        labels_pending=3,
        last_run_cost_usd=0.2,
    )
    assert ReviewStatusOut.model_validate(status.model_dump()) == status
    assert status.schedule.timezone == "Europe/Paris"
    with pytest.raises(ValidationError):
        ReviewRebuildRequest(mode="sideways")
