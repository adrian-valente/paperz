"""T19 (sprint 2): the API contract is pinned into the committed ``backend/openapi.json`` and
the new schemas are unit-tested. The route stubs themselves are exercised in
``test_api_s2_contract_stubs.py``.

Like ``test_api_contract.py`` (T8a), these tests check the committed OpenAPI file against the
app, so drift fails locally even before anything is committed.
"""

import json
from pathlib import Path
from uuid import UUID

from paperz.contracts.domain import ClassificationSource
from paperz.main import create_app
from paperz.schemas.admin import ReprocessFilter, UsageGroupBy, UsageResponse
from paperz.schemas.analysis import AnalysisStatus, ReprocessRequest
from paperz.schemas.papers import CitationEdge, PaperDetail, PaperListItem
from paperz.schemas.queue import QueueOverview

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.json"

EXPECTED_S2_ENDPOINTS: set[tuple[str, str]] = {
    ("/api/v1/papers/{paper_id}", "patch"),
    ("/api/v1/papers/{paper_id}/reprocess", "post"),
    ("/api/v1/papers/{paper_id}/citations", "get"),
    ("/api/v1/citations/{citation_id}", "patch"),
    ("/api/v1/graph/local", "get"),
    ("/api/v1/admin/taxonomy/paper-types", "get"),
    ("/api/v1/admin/taxonomy/paper-types/{key}", "put"),
    ("/api/v1/admin/taxonomy/paper-types/{key}/activate", "post"),
    ("/api/v1/admin/taxonomy/citation-types", "get"),
    ("/api/v1/admin/taxonomy/citation-types/{key}", "put"),
    ("/api/v1/admin/taxonomy/citation-types/{key}/activate", "post"),
    ("/api/v1/admin/prompts", "get"),
    ("/api/v1/admin/prompts/{task}", "put"),
    ("/api/v1/admin/prompts/{task}/activate", "post"),
    ("/api/v1/admin/prompts/{task}/versions", "get"),
    ("/api/v1/admin/models", "get"),
    ("/api/v1/admin/models/{task}", "put"),
    ("/api/v1/admin/reprocess", "post"),
    ("/api/v1/admin/reprocess/estimate", "post"),
    ("/api/v1/admin/usage", "get"),
}

EXPECTED_S2_SCHEMAS = {
    # paper detail additions
    "AnalysisStatus",
    "TypeRef",
    "TypeSuggestion",
    "PaperClassificationOut",
    "SummaryFieldOut",
    "SummaryOut",
    "SectionOut",
    "PaperPatchRequest",
    "ReprocessRequest",
    # citations
    "CitationTypeAssignment",
    "CitationContext",
    "CitationPatchRequest",
    # graph
    "GraphScope",
    "GraphNode",
    "GraphEdge",
    "LocalGraphResponse",
    # admin
    "PaperTypeOut",
    "PaperTypeUpdate",
    "PaperTypeListResponse",
    "CitationTypeOut",
    "CitationTypeUpdate",
    "CitationTypeListResponse",
    "ActivateVersionRequest",
    "PromptTemplateOut",
    "PromptTemplateUpdate",
    "PromptTemplateListResponse",
    "PromptVersionListResponse",
    "LlmModelsOut",
    "ModelUpdate",
    "ModelOut",
    "ReprocessFilter",
    "BulkReprocessRequest",
    "ReprocessEstimate",
    "BulkReprocessResponse",
    "UsageGroupBy",
    "UsageBucket",
    "UsageTotals",
    "UsageResponse",
    # the sprint-2 SSE event (contracts/events.py AnalysisProgress)
    "AnalysisProgress",
}


def test_committed_openapi_contains_all_s2_endpoints() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    actual = {(path, method) for path, ops in schema["paths"].items() for method in ops}
    missing = EXPECTED_S2_ENDPOINTS - actual
    assert not missing, f"missing endpoints in openapi.json: {sorted(missing)}"


def test_committed_openapi_contains_s2_schemas() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    missing = EXPECTED_S2_SCHEMAS - set(schema["components"]["schemas"])
    assert not missing, f"missing schemas in openapi.json: {sorted(missing)}"


def test_committed_openapi_matches_the_app() -> None:
    """Drift check (equivalent to ``make openapi-check``, but works on an uncommitted tree)."""
    committed = json.loads(OPENAPI_PATH.read_text())
    assert create_app().openapi() == committed


# --------------------------------------------------------------------------- schema unit tests
# ---------------------------------------------------------------------------


def test_analysis_status_values() -> None:
    assert {s.value for s in AnalysisStatus} == {
        "not_started",
        "running",
        "done",
        "stale",
        "failed",
    }


def test_reprocess_filter_values() -> None:
    assert {f.value for f in ReprocessFilter} == {"stale", "never_analyzed", "all"}
    assert {g.value for g in UsageGroupBy} == {"task", "model", "day"}


def test_paper_detail_s2_fields_default_additively() -> None:
    """The sprint-2 additions are optional with defaults, so sprint-1 constructions (T8b's
    ``_detail``) and clients keep working until T22 fills them."""
    detail = PaperDetail(
        id=UUID("11111111-1111-4111-8111-111111111111"),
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
        created_at="2026-11-28T09:00:00Z",
        updated_at="2026-11-28T09:00:00Z",
    )
    assert detail.classification is None
    assert detail.summary is None
    assert detail.sections == []
    assert detail.analysis_status is AnalysisStatus.NOT_STARTED
    assert detail.artifacts_by_kind == {}
    assert detail.artifacts == []


def test_paper_list_item_primary_type_is_optional() -> None:
    item = PaperListItem(
        id=UUID("11111111-1111-4111-8111-111111111111"),
        title="t",
        authors=[],
        year=None,
        venue=None,
        citation_key=None,
        status="ready",
        pdf_status="found",
        is_seed=True,
        min_depth=0,
        created_at="2026-11-28T09:00:00Z",
    )
    assert item.primary_type is None
    assert item.citing_count == 0


def test_citation_edge_s2_fields_default_additively() -> None:
    edge = CitationEdge(
        id=UUID("11111111-1111-4111-8111-111111111111"),
        citing=PaperListItem(
            id=UUID("22222222-2222-4222-8222-222222222222"),
            title="citing",
            authors=[],
            year=None,
            venue=None,
            citation_key=None,
            status="ready",
            pdf_status="found",
            is_seed=True,
            min_depth=0,
            created_at="2026-11-28T09:00:00Z",
        ),
        kind="library",
    )
    assert edge.types == []
    assert edge.human_override is False
    assert edge.llm_suggestion == []
    assert edge.context_details == []
    assert edge.contexts == []


def test_queue_overview_estimated_cost_defaults_to_none() -> None:
    overview = QueueOverview(paused=False, concurrency=1)
    assert overview.estimated_cost_usd is None


def test_reprocess_request_steps_optional() -> None:
    assert ReprocessRequest().steps is None
    assert ReprocessRequest(steps=["parse", "analyze"]).steps == ["parse", "analyze"]


def test_usage_response_from_to_alias() -> None:
    """``from``/``to`` are query aliases in the URL; the JSON uses the aliases too (FastAPI
    serializes response models by alias), and validation accepts them."""
    body = {
        "group_by": "day",
        "from": "2026-11-27T00:00:00Z",
        "to": "2026-11-29T00:00:00Z",
        "buckets": [
            {
                "key": "2026-11-28",
                "calls": 2,
                "input_tokens": 10,
                "output_tokens": 3,
                "cost_usd": 0.01,
            }
        ],
        "totals": {"calls": 2, "input_tokens": 10, "output_tokens": 3, "cost_usd": 0.01},
    }
    response = UsageResponse.model_validate(body)
    assert response.from_ is not None and response.to is not None
    dumped = response.model_dump(by_alias=True)
    assert "from" in dumped and "to" in dumped and "from_" not in dumped


def test_classification_sources_cover_llm_and_human() -> None:
    assert {s.value for s in ClassificationSource} == {"llm", "human"}
