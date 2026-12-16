"""The chat tool registry (sprint 7, lane C1): flat JSON Schemas for the model, and
``execute``'s error-as-data, timeout, size cap and structural shrinking (no database, no
network — dummy specs and a context without a sessionmaker)."""

import asyncio
import json
import uuid
from typing import Any

from pydantic import BaseModel, Field

from paperz.chat.tools import build_tool_registry
from paperz.chat.tools.registry import ToolRegistryImpl, _flatten_schema, _shrink_content
from paperz.contracts.chat import (
    TOOL_RESULT_MAX_CHARS,
    ChatScope,
    Evidence,
    ToolContext,
    ToolResult,
    ToolSpec,
    ToolSurface,
)
from paperz.contracts.fakes import FakeLlmClient


class _EchoArgs(BaseModel):
    text: str = Field(min_length=1, description="What to echo.")
    times: int = Field(default=1, ge=1, le=1000)


async def _echo(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
    return ToolResult(
        content={"text": args.text * args.times},
        evidence=[Evidence(paper_id=uuid.uuid4(), citation_key="k", kind="paper")],
        summary="echoed",
    )


async def _slow(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
    await asyncio.sleep(5)
    return ToolResult(content={"ok": True})  # pragma: no cover


async def _boom(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
    raise RuntimeError("secret-ish detail")  # pragma: no cover


ECHO = ToolSpec(
    name="echo",
    description="Echo.",
    args_model=_EchoArgs,
    handler=_echo,
    describe=lambda args: f"Echoed {args.text!r} ({args.times}x)",
    surfaces=frozenset({ToolSurface.CHAT}),
)
SLOW = ToolSpec(
    name="slow",
    description="Slow.",
    args_model=_EchoArgs,
    handler=_slow,
    describe=lambda args: "slow",
    surfaces=frozenset({ToolSurface.CHAT, ToolSurface.MCP}),
)
BOOM = ToolSpec(
    name="boom",
    description="Fails.",
    args_model=_EchoArgs,
    handler=_boom,
    describe=lambda args: "boom",
    surfaces=frozenset({ToolSurface.CHAT}),
)


def _ctx(surface: ToolSurface = ToolSurface.CHAT) -> ToolContext:
    return ToolContext(
        user_id=uuid.uuid4(),
        scope=ChatScope.LIBRARY,
        scope_paper_id=None,
        sessionmaker=None,  # type: ignore[arg-type]  # the dummy tools need no database
        llm=FakeLlmClient(),
        surface=surface,
    )


# --- the real registry's schemas are flat ----------------------------------------------------


def test_every_tool_schema_is_flat_for_every_surface() -> None:
    registry = build_tool_registry()
    for surface in (ToolSurface.CHAT, ToolSurface.MCP):
        tools = registry.chat_tools(surface)
        assert tools
        for tool in tools:
            encoded = json.dumps(tool.parameters)
            assert "$ref" not in encoded, f"{tool.name} has a $ref on {surface}"
            assert "$defs" not in encoded, f"{tool.name} has $defs on {surface}"
            assert tool.parameters.get("type") == "object"
            assert tool.description


def test_surfaces_project_propose_note_out_of_mcp() -> None:
    registry = build_tool_registry()
    chat_names = [s.name for s in registry.specs(ToolSurface.CHAT)]
    mcp_names = [s.name for s in registry.specs(ToolSurface.MCP)]
    assert "propose_note" in chat_names
    assert "propose_note" not in mcp_names
    assert set(mcp_names) == set(chat_names) - {"propose_note"}
    propose = next(s for s in registry.specs(ToolSurface.CHAT) if s.name == "propose_note")
    assert propose.read_only is False
    others = [s for s in registry.specs(ToolSurface.CHAT) if s.name != "propose_note"]
    assert all(spec.read_only for spec in others)


def test_flatten_schema_inlines_refs_and_drops_defs() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"$ref": "#/$defs/Inner"},
            "b": {"type": "array", "items": {"$ref": "#/$defs/Inner"}},
        },
        "$defs": {"Inner": {"type": "string", "description": "d"}},
    }
    flat = _flatten_schema(schema)
    assert flat == {
        "type": "object",
        "properties": {
            "a": {"type": "string", "description": "d"},
            "b": {"type": "array", "items": {"type": "string", "description": "d"}},
        },
    }


# --- execute: errors as data ------------------------------------------------------------------


async def test_execute_unknown_tool_and_off_surface_tool() -> None:
    registry = ToolRegistryImpl([ECHO])
    unknown = await registry.execute(_ctx(), "nope", "{}")
    assert unknown.error is not None and unknown.error.code == "unknown_tool"
    off_surface = await registry.execute(_ctx(ToolSurface.MCP), "echo", '{"text": "x"}')
    assert off_surface.error is not None and off_surface.error.code == "unknown_tool"


async def test_execute_invalid_json_and_validation_errors() -> None:
    registry = ToolRegistryImpl([ECHO])
    bad_json = await registry.execute(_ctx(), "echo", "not json")
    assert bad_json.error is not None and bad_json.error.code == "invalid_arguments"
    assert bad_json.error.hint
    bad_args = await registry.execute(_ctx(), "echo", '{"text": ""}')
    assert bad_args.error is not None and bad_args.error.code == "invalid_arguments"
    assert "text" in bad_args.error.message


async def test_execute_runs_the_handler_and_returns_its_result() -> None:
    registry = ToolRegistryImpl([ECHO])
    result = await registry.execute(_ctx(), "echo", '{"text": "ab", "times": 3}')
    assert result.error is None
    assert result.content == {"text": "ababab"}
    assert result.evidence and result.summary == "echoed"


async def test_execute_timeout_is_an_error_result() -> None:
    registry = ToolRegistryImpl([SLOW], tool_timeout_s=0.05)
    result = await registry.execute(_ctx(), "slow", '{"text": "x"}')
    assert result.error is not None and result.error.code == "timeout"
    assert result.error.hint


async def test_execute_unexpected_exception_is_tool_failed_and_logged(caplog: Any) -> None:
    registry = ToolRegistryImpl([BOOM])
    with caplog.at_level("ERROR", logger="paperz.chat.tools.registry"):
        result = await registry.execute(_ctx(), "boom", '{"text": "x"}')
    assert result.error is not None and result.error.code == "tool_failed"
    assert "secret-ish detail" not in result.error.message
    assert any("boom" in record.message for record in caplog.records)


# --- the size cap and the structural shrink (N1/R1/R2) ----------------------------------------


def test_shrink_cuts_the_longest_string_to_the_floor_first() -> None:
    """A long string is cut down to max(200, len//4), not to 8 characters."""
    content = {"items": [{"text": "a" * 500}], "note": "b" * 100}
    shrunk, did_shrink, _affected = _shrink_content(content, 200)
    assert did_shrink
    assert len(json.dumps(shrunk, ensure_ascii=False)) <= 200
    assert shrunk["note"] == "b" * 100  # untouched: the longest string was cut first
    assert len(shrunk["items"][0]["text"]) >= 8  # cut, with the marker


def test_shrink_drops_list_items_before_cutting_strings_below_the_floor() -> None:
    """N1(c): with a standalone long string and a big item list, the items are dropped while
    the string is only cut to the floor — never below it before items go."""
    content = {"note": "x" * 5000, "items": [{"n": i} for i in range(100)]}
    shrunk, did_shrink, affected = _shrink_content(content, 1000)
    assert did_shrink
    assert len(json.dumps(shrunk, ensure_ascii=False)) <= 1000
    kept = len(shrunk["items"])
    assert kept < 100, "items were dropped"
    assert affected == set(range(kept, 100)), "exactly the dropped items are affected"
    assert len(shrunk["note"]) >= 200, "the standalone string was not cut below the floor"
    assert [item["n"] for item in shrunk["items"]] == list(range(kept))


def test_shrink_pops_list_items_in_batches_and_fixes_the_cursor() -> None:
    """N1 + B3: 5000 small items converge within the iteration cap, the cursor stays truthful,
    and the affected set is exactly the dropped positions."""
    content = {
        "references": [{"n": i, "t": "x" * 4} for i in range(5000)],
        "next_cursor": "5000",
    }
    shrunk, did_shrink, affected = _shrink_content(content, 300)
    assert did_shrink
    assert len(json.dumps(shrunk, ensure_ascii=False)) <= 300
    kept = len(shrunk["references"])
    assert affected is not None
    assert kept == 5000 - len(affected)
    assert shrunk["next_cursor"] == str(kept), "the cursor stays truthful"
    assert affected == set(range(kept, 5000))
    assert [item["n"] for item in shrunk["references"]] == list(range(kept))


def test_shrink_below_floor_marks_the_owning_item() -> None:
    """A single-item list (nothing can be dropped) whose string is cut below the floor must
    still mark that item — this fails if step 3's affected.add is removed."""
    content = {"items": [{"text": "a" * 300}]}
    shrunk, did_shrink, affected = _shrink_content(content, 60)
    assert did_shrink
    assert len(json.dumps(shrunk, ensure_ascii=False)) <= 60
    assert len(shrunk["items"]) == 1, "nothing was dropped"
    assert affected == {0}, "the owning item is marked for its evidence to be dropped"


def test_shrink_marks_the_owning_item_when_a_nested_list_is_dropped() -> None:
    """Dropping from a nested list must mark the owning top-level item, not a bogus position."""
    content = {
        "items": [
            {"n": 0, "sentences": [{"s": "x" * 30} for _ in range(50)]},
            {"n": 1, "sentences": [{"s": "y" * 30} for _ in range(50)]},
        ]
    }
    shrunk, did_shrink, affected = _shrink_content(content, 400)
    assert did_shrink
    assert len(json.dumps(shrunk, ensure_ascii=False)) <= 400
    assert affected is not None and affected <= {0, 1}, (
        "only owning top-level item indexes are recorded"
    )


async def test_execute_notice_path_drops_all_evidence() -> None:
    """On the fallback notice (content that cannot be shrunk at all), execute drops ALL
    evidence, including entries without item_index."""

    async def handler(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
        # 1000 short string values, no list: nothing can be cut (each is under the floor) or
        # dropped, so the shrinker falls back to the notice
        content = {f"k{i}": "v" * 20 for i in range(1000)}
        return ToolResult(
            content=content,
            evidence=[
                Evidence(paper_id=uuid.uuid4(), citation_key="k", kind="paper"),
                Evidence(
                    paper_id=uuid.uuid4(),
                    citation_key="k",
                    kind="passage",
                    page_from=1,
                    item_index=0,
                ),
            ],
        )

    spec = ToolSpec(
        name="notice",
        description="Notice.",
        args_model=_EchoArgs,
        handler=handler,
        describe=lambda args: "notice",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "notice", '{"text": "x"}')
    assert result.truncated is True
    assert result.content.get("truncated") is True, "the notice replaced the content"
    assert result.evidence == [], "all evidence dropped on the notice path"


async def test_execute_deeply_nested_content_is_tool_failed_not_recursion_error() -> None:
    """2000-deep nesting: json.dumps raises RecursionError; execute returns tool_failed."""

    async def handler(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
        deep: Any = "leaf"
        for _ in range(2000):
            deep = {"n": deep}
        return ToolResult(content={"deep": deep})

    spec = ToolSpec(
        name="deep",
        description="Deep.",
        args_model=_EchoArgs,
        handler=handler,
        describe=lambda args: "deep",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "deep", '{"text": "x"}')
    assert result.error is not None and result.error.code == "tool_failed"
    assert result.content == {}


def test_shrink_fallback_notice_is_neutral_and_marks_everything() -> None:
    content = {"only": "z" * 50}  # nothing shrinkable at the floor, no list
    shrunk, did_shrink, affected = _shrink_content(content, 20)
    assert did_shrink and affected is None, "None = every item affected"
    assert shrunk["truncated"] is True
    assert "next_cursor" not in shrunk["hint"], "the fallback notice is cursor-neutral"
    json.dumps(shrunk)  # still valid JSON


def test_shrink_returns_unchanged_content_when_it_fits() -> None:
    content = {"a": "b"}
    shrunk, did_shrink, affected = _shrink_content(content, 100)
    assert shrunk == content and not did_shrink and affected == set()


async def test_execute_caps_an_oversized_result_exactly_with_truncated_and_hint() -> None:
    """R2: the final encoding respects TOOL_RESULT_MAX_CHARS exactly (room is reserved for
    the added keys), ``truncated`` is assigned, and the hint mentions next_cursor only for
    tools that have a cursor argument."""
    big = "y" * (TOOL_RESULT_MAX_CHARS + 500)

    async def handler(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
        return ToolResult(content={"text": big, "list": [{"i": i} for i in range(100)]})

    spec = ToolSpec(
        name="big",
        description="Big.",
        args_model=_EchoArgs,
        handler=handler,
        describe=lambda args: "big",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "big", '{"text": "x"}')
    assert result.truncated is True
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert result.content["truncated"] is True
    assert "next_cursor" not in result.content["hint"], "no cursor on this tool's args"
    assert len(result.content["list"]) == 100, (
        "items were not dropped while the string could shrink"
    )
    assert result.content["text"].endswith("…[truncated]")


async def test_execute_hint_mentions_next_cursor_for_tools_that_have_one() -> None:
    class _CursorArgs(BaseModel):
        cursor: int | None = None

    async def handler(_ctx: ToolContext, args: _CursorArgs) -> ToolResult:
        return ToolResult(content={"text": "z" * (TOOL_RESULT_MAX_CHARS + 100)})

    spec = ToolSpec(
        name="paged",
        description="Paged.",
        args_model=_CursorArgs,
        handler=handler,
        describe=lambda args: "paged",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "paged", "{}")
    assert result.truncated is True
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    assert "next_cursor" in result.content["hint"]


async def test_execute_drops_exactly_the_evidence_of_dropped_items() -> None:
    """N1(d): paginated items with short strings (so items really drop) carrying several
    evidence entries each (item_index set): the kept count, cursor and evidence are exact."""

    class _CursorArgs(BaseModel):
        cursor: int | None = None

    async def handler(_ctx: ToolContext, args: _CursorArgs) -> ToolResult:
        items = [{"n": i, "t": "q" * 8} for i in range(1500)]
        evidence = []
        for i in range(1500):
            evidence.append(
                Evidence(paper_id=uuid.uuid4(), citation_key=f"k{i}", kind="paper", item_index=i)
            )
            evidence.append(
                Evidence(
                    paper_id=uuid.uuid4(),
                    citation_key=f"k{i}",
                    page_from=i + 1,
                    page_to=i + 1,
                    kind="references",
                    item_index=i,
                )
            )
        return ToolResult(
            content={"references": items, "next_cursor": "1500"},
            evidence=evidence,
        )

    spec = ToolSpec(
        name="paged",
        description="Paged.",
        args_model=_CursorArgs,
        handler=handler,
        describe=lambda args: "paged",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "paged", "{}")
    assert result.truncated is True
    assert len(json.dumps(result.content, ensure_ascii=False)) <= TOOL_RESULT_MAX_CHARS
    kept = len(result.content["references"])
    assert kept < 1500, "items really dropped (their strings were too short to cut)"
    assert result.content["next_cursor"] == str(kept), "no item becomes unreachable"
    assert len(result.evidence) == 2 * kept, "exactly the kept items' evidence survives"
    assert {e.item_index for e in result.evidence} == set(range(kept))


async def test_execute_handler_returning_none_is_tool_failed() -> None:
    """R3: a handler returning None must not raise AttributeError."""

    async def handler(_ctx: ToolContext, args: _EchoArgs) -> ToolResult:
        return None  # type: ignore[return-value]

    spec = ToolSpec(
        name="none_tool",
        description="Returns None.",
        args_model=_EchoArgs,
        handler=handler,
        describe=lambda args: "none",
    )
    registry = ToolRegistryImpl([spec])
    result = await registry.execute(_ctx(), "none_tool", '{"text": "x"}')
    assert result.error is not None and result.error.code == "tool_failed"


async def test_describe_survives_a_broken_describe_lambda() -> None:
    """R3: a spec's describe exception becomes the generic label, not an error."""

    def broken(args: _EchoArgs) -> str:
        raise RuntimeError("boom")

    spec = ToolSpec(
        name="echo",
        description="Echo.",
        args_model=_EchoArgs,
        handler=_echo,
        describe=broken,
    )
    registry = ToolRegistryImpl([spec])
    assert registry.describe("echo", '{"text": "hi"}') == "Called echo"


async def test_describe_uses_the_validated_arguments() -> None:
    registry = ToolRegistryImpl([ECHO])
    assert registry.describe("echo", '{"text": "hi", "times": 2}') == "Echoed 'hi' (2x)"
    assert registry.describe("echo", "not json") == "Called echo"
    assert registry.describe("unknown", "{}") == "Called unknown"
