"""T40 (sprint 4): the search and annotations route contract — 401 without auth, 422 for invalid
parameters, the annotations stubs' 501 with a clear detail, and the routes' presence in the
committed OpenAPI contract.

``GET /search`` is implemented by T44 (the annotations routes stay T45's 501 stubs here); the
search tests below run it with the LLM dependency overridden by a fake, so no provider is called.

Same fixtures as ``test_api_papers.py`` (``test_api_support``): the app with ``current_user``
overridden, savepoint-wrapped.
"""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from paperz.api.search import get_llm_client
from paperz.contracts.annotations import MAX_QUOTE_CHARS, MAX_RECTS
from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.search import MAX_QUERY_CHARS, PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export

pytestmark = pytest.mark.db

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.json"

PAPER = uuid4()
ANNOTATION = uuid4()
CITED = uuid4()

SEARCH_PATH = "/api/v1/search"
ANNOTATIONS_PATH = f"/api/v1/papers/{PAPER}/annotations"
ANNOTATION_PATH = f"/api/v1/annotations/{ANNOTATION}"
# The OpenAPI document and the route table use path templates, not concrete ids.
ANNOTATIONS_TPL = "/api/v1/papers/{paper_id}/annotations"
ANNOTATION_TPL = "/api/v1/annotations/{annotation_id}"

VALID_ANNOTATION_BODY = {
    "artifact_id": str(uuid4()),
    "page": 2,
    "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}],
    "quote": "multi-head attention",
    "note_md": "key point",
    "color": "blue",
}


# --------------------------------------------------------------------------- auth
# ---------------------------------------------------------------------------


async def test_routes_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(SEARCH_PATH, params={"q": "graph"})).status_code == 401
    assert (await client.get(ANNOTATIONS_PATH)).status_code == 401
    assert (await client.post(ANNOTATIONS_PATH, json=VALID_ANNOTATION_BODY)).status_code == 401
    assert (await client.patch(ANNOTATION_PATH, json={"note_md": "x"})).status_code == 401
    assert (await client.delete(ANNOTATION_PATH)).status_code == 401


# ------------------------------------------------------- annotations 501 stubs (T45)
# (GET /search is implemented by T44 — see the tests above.)
# ---------------------------------------------------------------------------


async def test_search_returns_the_contract_response(
    authed: None, api_app: FastAPI, client: httpx.AsyncClient
) -> None:
    """T44 implemented ``GET /search``: 200 with the contract response shape (the LLM dependency
    is overridden with a fake, so no provider is called; the empty test DB yields no results)."""
    api_app.dependency_overrides[get_llm_client] = lambda: FakeLlmClient()
    try:
        response = await client.get(SEARCH_PATH, params={"q": "graph neural networks"})
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)
    assert response.status_code == 200
    body = response.json()
    for field in ("results", "total", "limit", "offset", "mode_used", "degraded"):
        assert field in body
    assert body["total"] == 0 and body["results"] == []


async def test_search_accepts_every_documented_parameter(
    authed: None, api_app: FastAPI, client: httpx.AsyncClient
) -> None:
    api_app.dependency_overrides[get_llm_client] = lambda: FakeLlmClient()
    try:
        response = await client.get(
            SEARCH_PATH,
            params={
                "q": "attention",
                "mode": "hybrid",
                "scope": "all",
                "type": "method",
                "label_id": str(uuid4()),
                "pool_id": str(uuid4()),
                "year_from": 2000,
                "year_to": 2026,
                "status": "ready",
                "cites": str(CITED),
                "citation_type": "uses_data",
                "limit": PAGE_SIZE_MAX,
                "offset": 40,
            },
        )
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)
    assert response.status_code == 200
    body = response.json()
    assert body["limit"] == PAGE_SIZE_MAX and body["offset"] == 40


# The annotation stubs were replaced by T45's implementation (tests in test_t45_*.py).


# --------------------------------------------------------------------------- validation (422)
# ---------------------------------------------------------------------------


async def test_search_parameter_validation(authed: None, client: httpx.AsyncClient) -> None:
    assert (await client.get(SEARCH_PATH)).status_code == 422  # q is required
    assert (await client.get(SEARCH_PATH, params={"q": ""})).status_code == 422
    assert (
        await client.get(SEARCH_PATH, params={"q": "x" * (MAX_QUERY_CHARS + 1)})
    ).status_code == 422
    assert (await client.get(SEARCH_PATH, params={"q": "x", "mode": "bogus"})).status_code == 422
    assert (await client.get(SEARCH_PATH, params={"q": "x", "scope": "bogus"})).status_code == 422
    assert (await client.get(SEARCH_PATH, params={"q": "x", "limit": 0})).status_code == 422
    assert (
        await client.get(SEARCH_PATH, params={"q": "x", "limit": PAGE_SIZE_MAX + 1})
    ).status_code == 422
    assert (await client.get(SEARCH_PATH, params={"q": "x", "offset": -1})).status_code == 422
    assert (await client.get(SEARCH_PATH, params={"q": "x", "year_from": 999})).status_code == 422
    # citation_type without cites is rejected.
    response = await client.get(SEARCH_PATH, params={"q": "x", "citation_type": "uses_data"})
    assert response.status_code == 422
    assert "cites" in response.json()["detail"]


async def test_annotation_body_validation(authed: None, client: httpx.AsyncClient) -> None:
    response = await client.post(ANNOTATIONS_PATH, json={})
    assert response.status_code == 422
    # page >= 1, 1..MAX_RECTS rects, quote 1..MAX_QUOTE_CHARS, note <= MAX_NOTE_CHARS.
    bad = {**VALID_ANNOTATION_BODY, "page": 0}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    bad = {**VALID_ANNOTATION_BODY, "rects": []}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    bad = {
        **VALID_ANNOTATION_BODY,
        "rects": [{"x0": 0.1, "y0": 0.2, "x1": 0.9, "y1": 0.25}] * (MAX_RECTS + 1),
    }
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    bad = {**VALID_ANNOTATION_BODY, "rects": [{"x0": 0.5, "y0": 0.2, "x1": 0.5, "y1": 0.3}]}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422  # x0 == x1
    bad = {**VALID_ANNOTATION_BODY, "quote": "x" * (MAX_QUOTE_CHARS + 1)}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    bad = {**VALID_ANNOTATION_BODY, "note_md": "x" * 10_001}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    bad = {**VALID_ANNOTATION_BODY, "color": "orange"}
    assert (await client.post(ANNOTATIONS_PATH, json=bad)).status_code == 422
    # PATCH: note_md <= MAX_NOTE_CHARS (10_000), color from the palette (explicit null clears
    # the note: covered by test_t45_annotations_api.py).
    bad = {"note_md": "x" * 10_001}
    assert (await client.patch(ANNOTATION_PATH, json=bad)).status_code == 422
    bad = {"color": "orange"}
    assert (await client.patch(ANNOTATION_PATH, json=bad)).status_code == 422


# --------------------------------------------------------------------------- OpenAPI contract
# ---------------------------------------------------------------------------


def test_openapi_contains_the_sprint4_routes_and_schemas() -> None:
    schema = json.loads(OPENAPI_PATH.read_text())
    paths = schema["paths"]
    assert set(paths[SEARCH_PATH]) == {"get"}
    assert set(paths[ANNOTATIONS_TPL]) == {"get", "post"}
    assert set(paths[ANNOTATION_TPL]) == {"patch", "delete"}
    assert paths[ANNOTATIONS_TPL]["post"]["requestBody"] is not None
    post_op = paths[ANNOTATIONS_TPL]["post"]
    assert post_op["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AnnotationOut"
    }
    assert paths[ANNOTATION_TPL]["delete"]["responses"]["204"]
    # Query params of GET /search.
    params = {p["name"]: p for p in paths[SEARCH_PATH]["get"]["parameters"]}
    for name in (
        "q",
        "mode",
        "scope",
        "type",
        "label_id",
        "pool_id",
        "year_from",
        "year_to",
        "status",
        "cites",
        "citation_type",
        "limit",
        "offset",
    ):
        assert name in params, name
    assert params["q"]["required"] is True
    assert params["q"]["schema"]["maxLength"] == MAX_QUERY_CHARS
    assert params["limit"]["schema"]["default"] == PAGE_SIZE_DEFAULT
    assert params["limit"]["schema"]["maximum"] == PAGE_SIZE_MAX
    assert params["mode"]["schema"]["default"] == "hybrid"
    assert params["scope"]["schema"]["default"] == "library"

    schemas = schema["components"]["schemas"]
    for name in (
        "SearchResponse",
        "SearchResult",
        "SearchPassage",
        "SnippetSegment",
        "PaperAnnotationsResponse",
        "AnnotationOut",
        "AnnotationCreate",
        "AnnotationUpdate",
        "AuthorRef",
        "ReaderInfo",
    ):
        assert name in schemas, name
    # SearchResponse fields, incl. degraded.
    response_props = schemas["SearchResponse"]["properties"]
    for field in ("results", "total", "limit", "offset", "mode_used", "degraded"):
        assert field in response_props, field
    passage_props = schemas["SearchPassage"]["properties"]
    for field in (
        "kind",
        "chunk_id",
        "annotation_id",
        "page_from",
        "page_to",
        "snippet",
        "author",
        "color",
    ):
        assert field in passage_props, field
    # PaperDetail gained reader + annotation_count (additive, with defaults).
    detail_props = schemas["PaperDetail"]["properties"]
    assert "reader" in detail_props and "annotation_count" in detail_props
    assert detail_props["reader"]["anyOf"][0] == {"$ref": "#/components/schemas/ReaderInfo"}
    assert detail_props["annotation_count"]["default"] == 0
    # Every field is documented (the frontend agents code against these descriptions).
    for name in (
        "SearchResponse",
        "SearchResult",
        "SearchPassage",
        "SnippetSegment",
        "PaperAnnotationsResponse",
        "AnnotationOut",
        "AnnotationCreate",
        "AnnotationUpdate",
        "ReaderInfo",
    ):
        for prop, spec in schemas[name]["properties"].items():
            assert spec.get("description"), f"{name}.{prop} lacks a description"


def test_app_openapi_matches_committed() -> None:
    from paperz.main import create_app

    assert create_app().openapi() == json.loads(OPENAPI_PATH.read_text())


def test_paper_detail_additive_defaults() -> None:
    from paperz.schemas.papers import PaperDetail

    assert PaperDetail.model_fields["reader"].default is None
    assert PaperDetail.model_fields["annotation_count"].default == 0
    assert PaperDetail.model_fields["reader"].is_required() is False


@pytest.mark.db
async def test_stub_route_declared_status_codes(api_app: FastAPI) -> None:
    """The 201/204 success codes are part of the contract even though the stub raises 501."""
    paths = api_app.openapi()["paths"]
    post_responses = paths[ANNOTATIONS_TPL]["post"]["responses"]
    assert "201" in post_responses
    assert post_responses["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/AnnotationOut"
    }
    assert "204" in paths[ANNOTATION_TPL]["delete"]["responses"]
