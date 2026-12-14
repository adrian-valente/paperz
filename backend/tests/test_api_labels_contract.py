"""The labels and reviews API contract: its endpoints and schemas are pinned into the committed
``backend/openapi.json`` (the drift check against the app is in ``test_api_contract.py``) and
the schemas are unit-tested (round-trips, validators, additive defaults). The routes themselves
are exercised in ``test_api_labels_contract_stubs.py``.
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
    ReviewTrigger,
)
from paperz.main import create_app
from paperz.schemas.analysis import ClassificationBasis, ReprocessRequest
from paperz.schemas.labels import (
    LabelCreate,
    LabelDetail,
    LabellingStatus,
    LabellingUpdate,
    LabelListResponse,
    LabelMergeRequest,
    LabelOut,
    LabelPapersRequest,
    LabelPapersResponse,
    LabelUpdate,
    PaperLabelAddRequest,
)
from paperz.schemas.papers import (
    LabeledPaperOut,
    PaperDetail,
    PaperLabelChip,
    PaperLabelOut,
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

LABEL_ID = UUID("20000000-0000-4000-8000-000000000002")
PAPER_ID = UUID("30000000-0000-4000-8000-000000000003")
REVISION_ID = UUID("40000000-0000-4000-8000-000000000004")
RUN_ID = UUID("50000000-0000-4000-8000-000000000005")
NOW = datetime(2026, 11, 30, 12, 0, 0, tzinfo=UTC)

EXPECTED_T30_ENDPOINTS: set[tuple[str, str]] = {
    # labels
    ("/api/v1/labels", "get"),
    ("/api/v1/labels", "post"),
    ("/api/v1/labels/recent", "get"),
    ("/api/v1/labels/{label_id}", "get"),
    ("/api/v1/labels/{label_id}", "patch"),
    ("/api/v1/labels/{label_id}/merge", "post"),
    # labelling settings + backfill
    ("/api/v1/labelling", "get"),
    ("/api/v1/labelling", "patch"),
    ("/api/v1/labelling/label-papers", "post"),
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
    # review status (there is no schedule route)
    ("/api/v1/reviews/status", "get"),
}

EXPECTED_T30_SCHEMAS = {
    # labels
    "LabelOut",
    "LabelListResponse",
    "LabelDetail",
    "LabelCreate",
    "LabelUpdate",
    "LabelMergeRequest",
    "PaperLabelAddRequest",
    "LabelPapersRequest",
    "LabelPapersResponse",
    "LabellingStatus",
    "LabellingUpdate",
    # paper-side label projections
    "PaperLabelChip",
    "PaperLabelOut",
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


def test_get_papers_declares_the_label_and_type_filters() -> None:
    schema = create_app().openapi()
    params = {p["name"]: p for p in schema["paths"]["/api/v1/papers"]["get"]["parameters"]}
    for name in ("label_id", "type"):
        assert name in params, f"missing query parameter {name} on GET /papers"
        assert params[name]["in"] == "query"
        assert params[name].get("description"), f"{name} must be documented"


def test_t30_stub_routes_are_documented() -> None:
    """Every label/review route carries a summary and a description, so the generated TS client
    and the docs read well, and none still documents a 501 stub answer."""
    schema = create_app().openapi()
    for path, method in EXPECTED_T30_ENDPOINTS:
        op = schema["paths"][path][method]
        assert op.get("summary"), f"{method.upper()} {path} has no summary"
        assert op.get("description"), f"{method.upper()} {path} has no description"
        assert "501" not in (op.get("description") or ""), (
            f"{method.upper()} {path} still documents a 501 stub answer"
        )


# --------------------------------------------------------------------------- schema round-trips
# ---------------------------------------------------------------------------


def _label_out() -> LabelOut:
    return LabelOut(
        id=LABEL_ID,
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


def test_label_schemas_round_trip() -> None:
    label = _label_out()
    assert LabelOut.model_validate(label.model_dump()) == label
    detail = LabelDetail(label=label, papers=[], next_cursor=None)
    assert LabelDetail.model_validate(detail.model_dump()) == detail
    listing = LabelListResponse(items=[label], total=1)
    assert LabelListResponse.model_validate(listing.model_dump()) == listing
    assert listing.items[0].paper_count == 12
    assert LabelCreate(name="new").name == "new"
    assert LabelUpdate.model_validate({"name": "renamed"}).name == "renamed"
    assert LabelMergeRequest(into=LABEL_ID).into == LABEL_ID


def test_labelling_schemas_round_trip() -> None:
    status = LabellingStatus(
        guidance="g",
        max_labels_per_paper=10,
        version=2,
        library_papers=17,
        current_papers=3,
    )
    assert LabellingStatus.model_validate(status.model_dump()) == status
    update = LabellingUpdate.model_validate({})
    assert update.guidance is None and update.max_labels_per_paper is None
    assert LabellingUpdate.model_validate(update.model_dump()) == update
    with pytest.raises(ValidationError):
        LabellingUpdate(guidance="x" * 2001)
    with pytest.raises(ValidationError):
        LabellingUpdate(max_labels_per_paper=0)
    with pytest.raises(ValidationError):
        LabellingUpdate(max_labels_per_paper=21)


def test_paper_label_add_request_requires_label_id_or_name() -> None:
    assert PaperLabelAddRequest(label_id=LABEL_ID).label_id == LABEL_ID
    ok = PaperLabelAddRequest(name="new label", description="d")
    assert ok.name == "new label"
    with pytest.raises(ValidationError):
        PaperLabelAddRequest()
    with pytest.raises(ValidationError):
        PaperLabelAddRequest(label_id=LABEL_ID, name="x")  # both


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
    chip = PaperLabelChip(id=LABEL_ID, name="diffusion models")
    assert PaperLabelChip.model_validate(chip.model_dump()) == chip
    entry = PaperLabelOut(
        label_id=LABEL_ID,
        name="diffusion models",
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
        source=PaperLabelSource.HUMAN,
        rejected=True,
        confidence=0.9,
        rationale="LLM suggestion kept for re-add",
        basis=ClassificationBasis.ABSTRACT,
    )
    assert removed.rejected is True
    # PaperDetail.labels is a flat PaperLabelOut[] and PaperListItem.labels carries {id, name} chips
    item = PaperListItem(
        id=PAPER_ID,
        title="A paper",
        authors=[],
        year=2026,
        venue=None,
        status="ready",
        pdf_status="found",
        in_library=True,
        citation_key="doe2026paper",
        labels=[chip],
        created_at=NOW,
    )
    assert PaperListItem.model_validate(item.model_dump()).labels[0].id == LABEL_ID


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
        in_library=True,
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
    """The label fields are optional with defaults, so constructions that omit them
    (``queue.service.list_item``) and older clients keep working."""
    item = PaperListItem(
        id=PAPER_ID,
        title="t",
        authors=[],
        year=None,
        venue=None,
        citation_key=None,
        status="ready",
        pdf_status="found",
        in_library=True,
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
        in_library=True,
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
        has_page=True,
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
    # a label whose page was never requested has has_page=false (the default)
    empty = ReviewPageOut(
        label_id=LABEL_ID, content_md="", updated_at=NOW, updated_by=ReviewAuthor.USER
    )
    assert empty.has_page is False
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
        last_run=run,
        labels_pending=3,
        last_run_cost_usd=0.2,
    )
    assert ReviewStatusOut.model_validate(status.model_dump()) == status
    with pytest.raises(ValidationError):
        ReviewRebuildRequest(mode="sideways")
