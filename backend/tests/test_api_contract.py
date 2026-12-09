"""The committed ``backend/openapi.json`` is the API contract (CI runs ``make openapi-check``).
These tests pin the papers/queue/events endpoints and response models into the schema and check
the committed file against the app, so drift fails locally even before anything is committed."""

import json
from pathlib import Path

from paperz.main import create_app

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.json"

EXPECTED_ENDPOINTS: set[tuple[str, str]] = {
    ("/api/v1/papers", "post"),
    ("/api/v1/papers", "get"),
    ("/api/v1/papers/{paper_id}", "get"),
    ("/api/v1/papers/{paper_id}/citations", "get"),
    ("/api/v1/papers/{paper_id}/pdf", "post"),
    ("/api/v1/queue", "get"),
    ("/api/v1/queue/pause", "post"),
    ("/api/v1/queue/resume", "post"),
    ("/api/v1/queue/items/{item_id}", "patch"),
    ("/api/v1/exploration-runs", "get"),
    ("/api/v1/exploration-runs/{run_id}/pause", "post"),
    ("/api/v1/exploration-runs/{run_id}/resume", "post"),
    ("/api/v1/exploration-runs/{run_id}/cancel", "post"),
    ("/api/v1/events", "get"),
}

EXPECTED_SCHEMAS = {
    "AddPaperRequest",
    "AddPaperResponse",
    "ArtifactOut",
    "AuthorOut",
    "CitationEdge",
    "CitationsResponse",
    "EventEnvelope",
    "ExplorationRunCounts",
    "ExplorationRunView",
    "PaperDetail",
    "PaperListItem",
    "PaperListResponse",
    "PaperQueueStatus",
    "PdfUploadResponse",
    "QueueItemPatch",
    "QueueItemView",
    "QueueOverview",
    "QueuePauseRequest",
    # the SSE event union from contracts/events.py
    "QueueItemChanged",
    "QueueStepChanged",
    "QueueStateChanged",
    "PaperStatusChanged",
    "ExplorationRunChanged",
    "SourcePaused",
}


def test_committed_openapi_contains_all_sprint_endpoints() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    actual = {(path, method) for path, ops in schema["paths"].items() for method in ops}
    missing = EXPECTED_ENDPOINTS - actual
    assert not missing, f"missing endpoints in openapi.json: {sorted(missing)}"


def test_committed_openapi_contains_contract_schemas() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    missing = EXPECTED_SCHEMAS - set(schema["components"]["schemas"])
    assert not missing, f"missing schemas in openapi.json: {sorted(missing)}"


def test_committed_openapi_matches_the_app() -> None:
    """Drift check (equivalent to ``make openapi-check``, but works on an uncommitted tree)."""
    committed = json.loads(OPENAPI_PATH.read_text())
    assert create_app().openapi() == committed
