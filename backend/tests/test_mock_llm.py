"""Tests for the T18 mock LLM endpoint (:mod:`paperz.devtools.mock_llm`).

The JSON-schema generator is checked against representative schemas (and, when T17's
``paperz.schemas.llm_outputs`` is present, against every output model's JSON schema), a small
validator in this file asserts the generated values are schema-valid, and the HTTP routes are
exercised in-process through ``httpx.ASGITransport`` — no network, no real provider.
"""

import hashlib
import importlib
import json
import math
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from paperz.contracts.fakes import fake_embedding
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.devtools.mock_llm import (
    LLM_CHAT_PATHS,
    LLM_EMBEDDING_PATHS,
    complete_from_request,
    embeddings_from_request,
    extract_echo_ids,
    generate_from_schema,
)
from paperz.devtools.mock_sources import create_app

# T17's output models, when merged: every one must accept the mock's answer.
try:
    _llm_outputs: Any = importlib.import_module("paperz.schemas.llm_outputs")
except ImportError:
    _llm_outputs = None


# --- a small JSON-Schema validator (the subset the generator supports) ------------


def _type_ok(instance: Any, type_name: str) -> bool:
    if type_name == "object":
        return isinstance(instance, dict)
    if type_name == "array":
        return isinstance(instance, list)
    if type_name == "string":
        return isinstance(instance, str)
    if type_name == "integer":
        return isinstance(instance, int) and not isinstance(instance, bool)
    if type_name == "number":
        return isinstance(instance, (int, float)) and not isinstance(instance, bool)
    if type_name == "boolean":
        return isinstance(instance, bool)
    if type_name == "null":
        return instance is None
    return True


def assert_valid(instance: Any, schema: Any, root: Any = None, path: str = "$") -> None:
    """Assert ``instance`` satisfies ``schema`` (the subset Pydantic emits); raise with path."""
    if root is None:
        root = schema
    if not isinstance(schema, dict):
        return
    if "$ref" in schema:
        assert_valid(instance, _resolve(root, str(schema["$ref"])), root, path)
        return
    for sub in schema.get("allOf", []) or []:
        assert_valid(instance, sub, root, path)
    for combiner in ("anyOf", "oneOf"):
        options = schema.get(combiner)
        if isinstance(options, list) and options:
            errors: list[str] = []
            for option in options:
                try:
                    assert_valid(instance, option, root, path)
                except AssertionError as exc:
                    errors.append(str(exc))
                else:
                    return
            raise AssertionError(f"{path}: matches none of {combiner} ({errors[:1]})")
    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: {instance!r} not in enum {schema['enum']!r}"
    if "const" in schema:
        assert instance == schema["const"], f"{path}: {instance!r} != const {schema['const']!r}"
    type_value = schema.get("type")
    if isinstance(type_value, list):
        assert any(_type_ok(instance, t) for t in type_value), (
            f"{path}: {instance!r} matches none of {type_value}"
        )
    elif isinstance(type_value, str):
        assert _type_ok(instance, type_value), f"{path}: {instance!r} is not {type_value}"
    if isinstance(instance, dict):
        props = schema.get("properties", {})
        props = props if isinstance(props, dict) else {}
        for name in schema.get("required", []) or []:
            assert name in instance, f"{path}: missing required property {name!r}"
        additional = schema.get("additionalProperties", True)
        for key, value in instance.items():
            if key in props:
                assert_valid(value, props[key], root, f"{path}.{key}")
            elif additional is False:
                raise AssertionError(f"{path}: additional property {key!r} not allowed")
            elif isinstance(additional, dict):
                assert_valid(value, additional, root, f"{path}.{key}")
    if isinstance(instance, list):
        min_items = schema.get("minItems")
        max_items = schema.get("maxItems")
        if isinstance(min_items, int):
            assert len(instance) >= min_items, f"{path}: fewer than {min_items} items"
        if isinstance(max_items, int):
            assert len(instance) <= max_items, f"{path}: more than {max_items} items"
        prefix = schema.get("prefixItems")
        if isinstance(prefix, list):
            for i, sub in enumerate(prefix):
                if i < len(instance):
                    assert_valid(instance[i], sub, root, f"{path}[{i}]")
        items = schema.get("items")
        if isinstance(items, dict):
            start = len(prefix) if isinstance(prefix, list) else 0
            for i in range(start, len(instance)):
                assert_valid(instance[i], items, root, f"{path}[{i}]")
    if isinstance(instance, str):
        min_length = schema.get("minLength")
        max_length = schema.get("maxLength")
        if isinstance(min_length, int):
            assert len(instance) >= min_length, f"{path}: shorter than {min_length}"
        if isinstance(max_length, int):
            assert len(instance) <= max_length, f"{path}: longer than {max_length}"
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        minimum = schema.get("minimum")
        maximum = schema.get("maximum")
        exclusive_min = schema.get("exclusiveMinimum")
        exclusive_max = schema.get("exclusiveMaximum")
        if isinstance(minimum, (int, float)):
            assert instance >= minimum, f"{path}: {instance} < minimum {minimum}"
        if isinstance(maximum, (int, float)):
            assert instance <= maximum, f"{path}: {instance} > maximum {maximum}"
        if isinstance(exclusive_min, (int, float)):
            assert instance > exclusive_min, f"{path}: {instance} <= exclusiveMinimum"
        if isinstance(exclusive_max, (int, float)):
            assert instance < exclusive_max, f"{path}: {instance} >= exclusiveMaximum"


def _resolve(root: Any, ref: str) -> Any:
    node: Any = root
    for part in ref[2:].split("/"):
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


# --- representative schemas ---------------------------------------------------------

COMPOSITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "primary_type": {"enum": ["observation", "method", "theory", "proof", "review", "opinion"]},
        "secondary_types": {
            "type": "array",
            "items": {"enum": ["observation", "method", "review"]},
        },
        "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "count": {"type": "integer", "minimum": 5, "maximum": 9},
        "rationale": {"type": "string", "minLength": 10},
        "flag": {"type": "boolean"},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "maybe": {"type": ["string", "null"]},
        "nested": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "edges": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "type": "object",
                        "properties": {
                            "edge_id": {"type": "string"},
                            "types": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        },
                        "required": ["edge_id", "types"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["ok", "edges"],
            "additionalProperties": False,
        },
        "extra": {"type": "object", "additionalProperties": {"type": "integer"}},
    },
    "required": ["primary_type", "confidence", "rationale", "nested"],
    "additionalProperties": False,
}

DEFS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"$ref": "#/$defs/Edge"}}},
    "required": ["items"],
    "additionalProperties": False,
    "$defs": {
        "Edge": {
            "type": "object",
            "properties": {
                "edge_id": {"type": "string"},
                "kind": {"$ref": "#/$defs/Kind"},
            },
            "required": ["edge_id", "kind"],
            "additionalProperties": False,
        },
        "Kind": {"enum": ["uses_data", "uses_method", "builds_on", "background"]},
    },
}

FORMAT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "url": {"type": "string", "format": "uri"},
        "mail": {"type": "string", "format": "email"},
        "day": {"type": "string", "format": "date"},
        "when": {"type": "string", "format": "date-time"},
        "uuid": {"type": "string", "format": "uuid"},
    },
    "required": ["url", "mail", "day", "when", "uuid"],
    "additionalProperties": False,
}


def _chat_body(schema: dict[str, Any], user: str, *, name: str = "Output") -> dict[str, Any]:
    return {
        "model": "mistral/mistral-large-4",
        "messages": [
            {"role": "system", "content": "You are a mock."},
            {"role": "user", "content": user},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": name, "schema": schema, "strict": True},
        },
    }


# --- generator tests -----------------------------------------------------------------


def test_generator_composite_schema_is_valid_and_deterministic() -> None:
    first = generate_from_schema(COMPOSITE_SCHEMA, seed="seed-1")
    second = generate_from_schema(COMPOSITE_SCHEMA, seed="seed-1")
    assert first == second
    assert_valid(first, COMPOSITE_SCHEMA)
    # Required fields are always present; the nested edge array is non-empty.
    assert first["primary_type"] in COMPOSITE_SCHEMA["properties"]["primary_type"]["enum"]
    assert first["nested"]["edges"], "minItems=1 must be honoured"
    assert 5 <= first["count"] <= 9 if "count" in first else True
    # A different seed produces a different answer (sha256-derived, so effectively always).
    other = generate_from_schema(COMPOSITE_SCHEMA, seed="seed-2")
    assert_valid(other, COMPOSITE_SCHEMA)
    assert other != first


def test_generator_nullable_anyof_and_type_list() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "a": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "b": {"type": ["integer", "null"]},
        },
        "required": ["a", "b"],
    }
    value = generate_from_schema(schema, seed="s")
    assert_valid(value, schema)
    # Non-null options are preferred so outputs stay non-trivial.
    assert isinstance(value["a"], str)
    assert isinstance(value["b"], int)


def test_generator_array_bounds_and_prefix_items() -> None:
    schema: dict[str, Any] = {
        "type": "array",
        "minItems": 2,
        "maxItems": 5,
        "items": {"type": "string"},
    }
    for seed in ("a", "b", "c", "d"):
        value = generate_from_schema(schema, seed=seed)
        assert_valid(value, schema)
        assert 2 <= len(value) <= 5
    tuple_schema: dict[str, Any] = {
        "type": "array",
        "prefixItems": [{"type": "string"}, {"type": "integer"}],
        "items": {"type": "boolean"},
        "minItems": 2,
    }
    value = generate_from_schema(tuple_schema, seed="t")
    assert_valid(value, tuple_schema)
    assert isinstance(value[0], str) and isinstance(value[1], int)


def test_generator_refs_into_defs() -> None:
    value = generate_from_schema(DEFS_SCHEMA, seed="refs")
    assert_valid(value, DEFS_SCHEMA)
    assert value["items"], "array without minItems still gets at least one item"
    assert all(set(item) == {"edge_id", "kind"} for item in value["items"])


def test_generator_string_formats() -> None:
    value = generate_from_schema(FORMAT_SCHEMA, seed="fmt")
    assert_valid(value, FORMAT_SCHEMA)
    assert value["url"].startswith("https://")
    assert "@" in value["mail"]
    assert len(value["day"]) == 10
    assert "T" in value["when"]
    assert len(value["uuid"]) == 36


def test_generator_additional_properties_dict() -> None:
    schema: dict[str, Any] = {"type": "object", "additionalProperties": {"type": "integer"}}
    value = generate_from_schema(schema, seed="ap")
    assert_valid(value, schema)
    assert all(isinstance(v, int) for v in value.values())


def test_generator_strings_derive_from_field_name_and_seed() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"rationale": {"type": "string"}},
        "required": ["rationale"],
    }
    value = generate_from_schema(schema, seed="req-hash-1")
    assert_valid(value, schema)
    assert "rationale" in value["rationale"]
    other = generate_from_schema(schema, seed="req-hash-2")
    assert other["rationale"] != value["rationale"]


@pytest.mark.skipif(_llm_outputs is None, reason="T17 paperz.schemas.llm_outputs not merged yet")
def test_generator_against_all_t17_output_models() -> None:
    models = [
        obj
        for name in dir(_llm_outputs)
        if not name.startswith("_")
        for obj in [getattr(_llm_outputs, name)]
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not BaseModel
    ]
    assert models, "no output models found in paperz.schemas.llm_outputs"
    for model in models:
        schema = model.model_json_schema()
        seed = hashlib.sha256(model.__name__.encode()).hexdigest()
        value = generate_from_schema(schema, seed=seed)
        assert_valid(value, schema)
        model.model_validate(value)  # and it validates as the Pydantic model


# --- edge-id echo --------------------------------------------------------------------


def test_extract_echo_ids_from_prompt_json() -> None:
    edge_list = '[{"edge_id": "e-1", "ctx": "x"}, {"edge_id": "e-2"}, "e-3"]'
    messages = [{"role": "user", "content": f"Edges to classify:\n{edge_list}\nDone."}]
    assert extract_echo_ids(messages) == ["e-1", "e-2", "e-3"]
    assert extract_echo_ids([{"role": "user", "content": "no json here"}]) == []
    assert extract_echo_ids(
        [{"role": "user", "content": '[{"id": "a"}, {"id": "a"}, {"other": 1}]'}]
    ) == ["a"]


def test_complete_echoes_one_item_per_edge_id() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "edge_id": {"type": "string"},
                        "label": {"type": "string"},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    },
                    "required": ["edge_id", "label", "confidence"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["results"],
        "additionalProperties": False,
    }
    edges = '[{"edge_id": "edge-9"}, {"edge_id": "edge-4"}, {"edge_id": "edge-7"}]'
    body = _chat_body(schema, f"Classify the citation edges: {edges}")
    response = complete_from_request(body)
    content = json.loads(response["choices"][0]["message"]["content"])
    assert_valid(content, schema)
    assert [item["edge_id"] for item in content["results"]] == ["edge-9", "edge-4", "edge-7"]


def test_complete_plain_id_list_echo() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "value": {"type": "integer"}},
                    "required": ["id", "value"],
                },
            }
        },
        "required": ["items"],
    }
    body = _chat_body(schema, 'ids: ["x1", "x2"]')
    content = json.loads(complete_from_request(body)["choices"][0]["message"]["content"])
    assert [item["id"] for item in content["items"]] == ["x1", "x2"]


# --- request/response shape -----------------------------------------------------------


def test_complete_is_deterministic_per_input_and_reports_usage() -> None:
    body = _chat_body(COMPOSITE_SCHEMA, "Summarise this synthetic paper.")
    first = complete_from_request(body)
    second = complete_from_request(body)
    assert first == second
    assert first["id"].startswith("chatcmpl-")
    assert first["object"] == "chat.completion"
    assert first["model"] == "mistral/mistral-large-4"
    choice = first["choices"][0]
    assert choice["finish_reason"] == "stop"
    assert choice["message"]["role"] == "assistant"
    content = json.loads(choice["message"]["content"])
    assert_valid(content, COMPOSITE_SCHEMA)
    usage = first["usage"]
    assert usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"]
    assert usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0
    other = complete_from_request(_chat_body(COMPOSITE_SCHEMA, "A different paper entirely."))
    assert other["choices"][0]["message"]["content"] != choice["message"]["content"]


def test_complete_without_json_schema_returns_json_object() -> None:
    body = {
        "model": "m",
        "messages": [{"role": "user", "content": "hi"}],
        "response_format": {"type": "json_object"},
    }
    response = complete_from_request(body)
    content = json.loads(response["choices"][0]["message"]["content"])
    assert isinstance(content, dict)


def test_embeddings_are_deterministic_unit_vectors_with_index() -> None:
    body = {"model": "mistral-embed", "input": ["paper one", "paper two"]}
    first = embeddings_from_request(body)
    second = embeddings_from_request(body)
    assert first == second
    assert first["object"] == "list"
    assert first["model"] == "mistral-embed"
    assert [item["index"] for item in first["data"]] == [0, 1]
    for item, text in zip(first["data"], ["paper one", "paper two"], strict=True):
        vector = item["embedding"]
        assert len(vector) == EMBEDDING_DIM
        assert vector == fake_embedding(text)
        norm = math.sqrt(sum(v * v for v in vector))
        assert norm == pytest.approx(1.0, abs=1e-9)
    assert first["usage"]["total_tokens"] == first["usage"]["prompt_tokens"] > 0
    single = embeddings_from_request({"model": "mistral-embed", "input": "only one"})
    assert len(single["data"]) == 1


# --- HTTP routes (in-process) ----------------------------------------------------------


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock.test")


async def test_chat_completions_served_on_all_base_spellings() -> None:
    app = create_app(synthetic=True)
    async with _client(app) as client:
        body = _chat_body(COMPOSITE_SCHEMA, "hello mock")
        for path in LLM_CHAT_PATHS:
            response = await client.post(path, json=body)
            assert response.status_code == 200, path
            payload = response.json()
            content = json.loads(payload["choices"][0]["message"]["content"])
            assert_valid(content, COMPOSITE_SCHEMA)
            assert payload["usage"]["total_tokens"] > 0


async def test_chat_completions_rejects_malformed_body() -> None:
    app = create_app()
    async with _client(app) as client:
        response = await client.post(
            "/llm/v1/chat/completions",
            content=b"{not json",
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 400
        response = await client.post("/llm/v1/chat/completions", json=[1, 2, 3])
        assert response.status_code == 400


async def test_embeddings_route_serves_all_base_spellings() -> None:
    app = create_app(synthetic=True)
    async with _client(app) as client:
        for path in LLM_EMBEDDING_PATHS:
            response = await client.post(
                path, json={"model": "mistral-embed", "input": ["a", "b", "c"]}
            )
            assert response.status_code == 200, path
            payload = response.json()
            assert [item["index"] for item in payload["data"]] == [0, 1, 2]
            assert all(len(item["embedding"]) == EMBEDDING_DIM for item in payload["data"])


async def test_healthz_reports_the_sprint2_mocks() -> None:
    app = create_app(synthetic=True)
    async with _client(app) as client:
        payload = (await client.get("/healthz")).json()
    assert payload["grobid_mock"] is True
    assert payload["llm_mock"] is True
    assert payload["tei_fixtures"] > 0
