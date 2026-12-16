"""The chat tool registry (sprint 7, lane C1): the one implementation of
:class:`~paperz.contracts.chat.ToolRegistry` the harness and the MCP server share.

- :meth:`ToolRegistryImpl.specs` / :meth:`ToolRegistryImpl.chat_tools` project the collected
  tool specs per surface; ``chat_tools`` inlines every ``$ref``/``$defs`` into a **flat** JSON
  Schema, because Mistral rejects them.
- :meth:`ToolRegistryImpl.execute` validates the arguments (errors come back as
  ``ToolResult.error``), runs the handler under the scope's per-tool timeout, and bounds the
  result: past ``TOOL_RESULT_MAX_CHARS`` the content is shrunk **structurally** — the longest
  text fields are shortened and list items are dropped from the end, never cutting JSON
  mid-string — with ``truncated=True`` and a hint for the model. Unknown tools, tools off the
  caller's surface, timeouts and unexpected handler exceptions are all error results; the
  registry never raises for them.
- :meth:`ToolRegistryImpl.describe` gives the UI's activity line from the validated arguments.
"""

import asyncio
import json
import logging
from copy import deepcopy
from typing import Any

from pydantic import ValidationError

from paperz.contracts.chat import (
    BUDGETS,
    TOOL_RESULT_MAX_CHARS,
    ToolContext,
    ToolError,
    ToolRegistry,
    ToolResult,
    ToolSpec,
    ToolSurface,
)
from paperz.contracts.llm import ChatTool

__all__ = ["ToolRegistryImpl", "build_tool_registry"]

logger = logging.getLogger(__name__)


def _flatten_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Inline every ``$ref`` (into ``$defs``/``definitions``) of a JSON Schema, recursively, and
    drop the now-unused defs: the flat schema Mistral accepts. Cycles resolve to the empty
    object (they cannot occur in the tools' argument models)."""

    def resolve(node: Any, stack: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                if ref in stack:
                    return {k: resolve(v, stack) for k, v in node.items() if k != "$ref"}
                target = _resolve_pointer(schema, ref)
                if target is not None:
                    merged = {
                        **resolve(target, (*stack, ref)),
                        **{k: v for k, v in node.items() if k != "$ref"},
                    }
                    return {k: resolve(v, stack) for k, v in merged.items()}
                return {k: resolve(v, stack) for k, v in node.items() if k != "$ref"}
            return {k: resolve(v, stack) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(item, stack) for item in node]
        return node

    flat = resolve(schema, ())
    if isinstance(flat, dict):
        flat.pop("$defs", None)
        flat.pop("definitions", None)
        return flat
    return {}


def _resolve_pointer(root: Any, ref: str) -> Any:
    """Resolve a local ``#/...`` JSON pointer against ``root``."""
    if not ref.startswith("#/"):
        return None
    node = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, list) and part.isdigit():
            node = node[int(part)]
        else:
            return None
    return node


#: The hint the model sees when a tool result was truncated (tools with a ``cursor`` argument
#: mention ``next_cursor``; the others get the generic wording).
TRUNCATION_HINT = (
    "the result was truncated to fit {cap} characters; narrow the query, lower the limit, "
    "or follow next_cursor"
)
TRUNCATION_HINT_NO_CURSOR = (
    "the result was truncated to fit {cap} characters; narrow the query or lower the limit"
)


def _walk_strings(
    node: Any, out: list[tuple[Any, Any, str, int | None]], item_index: int | None
) -> None:
    """Collect ``(container, key, value, item_index)`` of every string leaf. ``item_index`` is the
    position of the owning item when the string lives inside an element of a top-level list."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str):
                out.append((node, key, value, item_index))
            else:
                _walk_strings(value, out, item_index)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, str):
                out.append((node, index, value, item_index))
            else:
                _walk_strings(value, out, item_index)


def _collect_strings(root: Any) -> list[tuple[Any, Any, str, int | None]]:
    """All string leaves of ``root``, with the top-level list item index where applicable."""
    out: list[tuple[Any, Any, str, int | None]] = []
    if isinstance(root, dict):
        for key, value in root.items():
            if isinstance(value, str):
                out.append((root, key, value, None))
            elif isinstance(value, list):
                for index, item in enumerate(value):
                    _walk_strings(item, out, index)
            else:
                _walk_strings(value, out, None)
    else:
        _walk_strings(root, out, None)
    return out


def _walk_lists(
    node: Any, out: list[tuple[Any, Any, list[Any], int | None]], item_index: int | None
) -> None:
    """Collect ``(container, key, items, item_index)`` of every list with more than one item;
    ``item_index`` is the owning top-level list item when the list is nested inside one."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, list):
                if len(value) > 1:
                    out.append((node, key, value, item_index))
                _walk_lists(value, out, item_index)
            else:
                _walk_lists(value, out, item_index)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            if isinstance(value, list):
                if len(value) > 1:
                    out.append((node, index, value, item_index))
                _walk_lists(value, out, item_index)
            else:
                _walk_lists(value, out, item_index)


def _collect_lists(root: Any) -> list[tuple[Any, Any, list[Any], int | None]]:
    """All lists with more than one item, root-level ones first (their positions are item
    indexes), then nested ones (carrying the owning top-level item index)."""
    out: list[tuple[Any, Any, list[Any], int | None]] = []
    if isinstance(root, dict):
        for key, value in root.items():
            if isinstance(value, list):
                if len(value) > 1:
                    out.append((root, key, value, None))
                for index, item in enumerate(value):
                    _walk_lists(item, out, index)
            else:
                _walk_lists(value, out, None)
    else:
        _walk_lists(root, out, None)
    return out


#: The floor a string may be cut down to before list items are dropped instead:
#: ``max(200, len // 4)``.
STRING_FLOOR = 200


def _shrink_content(content: Any, cap: int) -> tuple[Any, bool, set[int] | None]:
    """Shrink ``content`` until its JSON encoding fits ``cap`` characters, structurally, never
    cutting JSON mid-string. Returns the (possibly unchanged) content, whether anything was
    shrunk, and the set of affected top-level item indexes (``None`` = every item, when the
    whole result was replaced by the notice) so the caller can drop exactly their evidence.

    Order: cut the longest text fields down to the floor (``max(200, len // 4)``); then drop
    list items from the end in batches (fixing a ``next_cursor`` on the parent dict, which the
    paginated tools set to ``offset + len(items)``); only then cut strings below the floor
    (marking the item that holds them); the notice is the last resort."""
    shrunk = deepcopy(content)
    did_shrink = False
    affected: set[int] = set()
    for _ in range(200):
        encoded = json.dumps(shrunk, ensure_ascii=False, default=str)
        if len(encoded) <= cap:
            return shrunk, did_shrink, affected
        excess = len(encoded) - cap
        # 1. cut the longest string down to the floor, if that shrinks it
        strings = _collect_strings(shrunk)
        if strings:
            container, key, value, item_index = max(strings, key=lambda item: len(item[2]))
            floor = max(STRING_FLOOR, len(value) // 4)
            new_len = max(floor, len(value) - excess - 24)  # room for the marker and quotes
            if len(value) > new_len + 13:
                container[key] = value[:new_len].rstrip() + " …[truncated]"
                did_shrink = True
                if new_len < floor and item_index is not None:
                    affected.add(item_index)
                continue
        # 2. drop list items from the end, in batches (root lists first: their positions are
        # item indexes; nested lists mark their owning top-level item instead)
        lists = _collect_lists(shrunk)
        if lists:
            container, key, items, owner = max(lists, key=lambda item: len(item[2]))
            batch = max(1, -(-len(items) // 20))  # ~5% per iteration, so big lists converge
            if owner is None:
                for position in range(len(items) - batch, len(items)):
                    affected.add(position)
            else:
                affected.add(owner)
            del items[len(items) - batch :]
            if isinstance(container, dict):
                cursor = container.get("next_cursor")
                if isinstance(cursor, str) and cursor.isdigit():
                    container["next_cursor"] = str(max(0, int(cursor) - batch))
            did_shrink = True
            continue
        # 3. nothing left but strings at/below the floor: cut below the floor, marking the item
        if strings:
            container, key, value, item_index = max(strings, key=lambda item: len(item[2]))
            new_len = max(8, len(value) - excess - 24)
            if len(value) > new_len + 13:
                container[key] = value[:new_len].rstrip() + " …[truncated]"
                if item_index is not None:
                    affected.add(item_index)
                did_shrink = True
                continue
        break
    # Last resort: nothing shrinkable left — replace the content, every item is affected.
    return (
        {
            "truncated": True,
            "hint": f"the result exceeded {cap} characters and could not be shrunk; narrow the "
            "query or lower the limit",
        },
        True,
        None,
    )


class ToolRegistryImpl:
    """The one :class:`ToolRegistry`: the collected specs, projected per surface."""

    def __init__(self, specs: list[ToolSpec[Any]], *, tool_timeout_s: float | None = None) -> None:
        self._specs: dict[str, ToolSpec[Any]] = {spec.name: spec for spec in specs}
        self._tool_timeout_s = tool_timeout_s

    def specs(self, surface: ToolSurface) -> list[ToolSpec[Any]]:
        return [spec for spec in self._specs.values() if surface in spec.surfaces]

    def get(self, name: str) -> ToolSpec[Any] | None:
        return self._specs.get(name)

    def chat_tools(self, surface: ToolSurface) -> list[ChatTool]:
        return [
            ChatTool(
                name=spec.name,
                description=spec.description,
                parameters=_flatten_schema(spec.args_model.model_json_schema()),
            )
            for spec in self.specs(surface)
        ]

    def describe(self, name: str, arguments_json: str) -> str:
        spec = self._specs.get(name)
        if spec is None:
            return f"Called {name}"
        try:
            args = spec.args_model.model_validate_json(arguments_json)
        except (ValidationError, ValueError):
            return f"Called {name}"
        try:
            return spec.describe(args)
        except Exception:
            logger.exception("chat tool %s describe failed", name)
            return f"Called {name}"

    async def execute(self, ctx: ToolContext, name: str, arguments_json: str) -> ToolResult:
        spec = self._specs.get(name)
        if spec is None or ctx.surface not in spec.surfaces:
            return ToolResult(
                error=ToolError(
                    code="unknown_tool",
                    message=f"no tool named {name!r} is available on this surface",
                    hint="Call one of the available tools instead.",
                ),
                summary=f"unknown tool {name}",
            )
        try:
            args = spec.args_model.model_validate_json(arguments_json)
        except ValidationError as exc:
            return ToolResult(
                error=ToolError(
                    code="invalid_arguments",
                    message=str(exc.errors(include_url=False))[:500],
                    hint="Fix the arguments to match the tool's schema and call it again.",
                ),
                summary="invalid arguments",
            )
        except ValueError:
            return ToolResult(
                error=ToolError(
                    code="invalid_arguments",
                    message="the arguments are not valid JSON",
                    hint="Send the arguments as a JSON object matching the tool's schema.",
                ),
                summary="invalid arguments",
            )
        timeout = (
            self._tool_timeout_s
            if self._tool_timeout_s is not None
            else BUDGETS[ctx.scope].tool_timeout_s
        )
        try:
            result = await asyncio.wait_for(spec.handler(ctx, args), timeout=timeout)
        except TimeoutError:
            return ToolResult(
                error=ToolError(
                    code="timeout",
                    message=f"{name} did not finish within {timeout:.0f}s",
                    hint="Narrow the arguments (smaller page range or limit) and call it again.",
                ),
                summary=f"{name} timed out",
            )
        except Exception:
            logger.exception("chat tool %s failed unexpectedly", name)
            return ToolResult(
                error=ToolError(
                    code="tool_failed",
                    message=f"{name} failed unexpectedly",
                    hint="Try again with different arguments, or answer without this tool.",
                ),
                summary=f"{name} failed",
            )
        if result is None:
            logger.error("chat tool %s returned None", name)
            return ToolResult(
                error=ToolError(
                    code="tool_failed",
                    message=f"{name} failed unexpectedly",
                    hint="Try again with different arguments, or answer without this tool.",
                ),
                summary=f"{name} failed",
            )
        try:
            encoded = json.dumps(result.content, ensure_ascii=False, default=str)
        except Exception:
            # e.g. RecursionError on pathologically deep content
            logger.exception("chat tool %s result could not be encoded", name)
            return ToolResult(
                error=ToolError(
                    code="tool_failed",
                    message=f"{name} failed unexpectedly",
                    hint="Try again with different arguments, or answer without this tool.",
                ),
                summary=f"{name} failed",
            )
        if len(encoded) > TOOL_RESULT_MAX_CHARS:
            try:
                has_cursor = "cursor" in (
                    spec.args_model.model_json_schema().get("properties") or {}
                )
                hint_template = TRUNCATION_HINT if has_cursor else TRUNCATION_HINT_NO_CURSOR
                hint = hint_template.format(cap=TOOL_RESULT_MAX_CHARS)
                # Reserve room for the two keys added below, so the final encoding respects the
                # cap exactly.
                reserve = len(json.dumps({"truncated": True, "hint": hint}, ensure_ascii=False)) + 2
                shrunk, did_shrink, affected = _shrink_content(
                    result.content, TOOL_RESULT_MAX_CHARS - reserve
                )
                if did_shrink and isinstance(shrunk, dict):
                    shrunk["truncated"] = True
                    shrunk["hint"] = hint
                # Never keep evidence for content that was cut away or dropped: the tools attach
                # an item_index to each item's evidence, so dropping/cutting an item drops
                # exactly its evidence.
                evidence = result.evidence
                if did_shrink:
                    if affected is None:
                        evidence = []  # the notice path: no content survived, no evidence
                    else:
                        evidence = [
                            e
                            for e in evidence
                            if e.item_index is None or e.item_index not in affected
                        ]
                return result.model_copy(
                    update={"content": shrunk, "truncated": True, "evidence": evidence}
                )
            except Exception:
                logger.exception("chat tool %s result could not be shrunk", name)
                return ToolResult(
                    error=ToolError(
                        code="tool_failed",
                        message=f"{name} failed unexpectedly",
                        hint="Try again with different arguments, or answer without this tool.",
                    ),
                    summary=f"{name} failed",
                )
        return result


def build_tool_registry(**kwargs: Any) -> ToolRegistry:
    """The registry of every library tool: the modules' ``TOOLS`` lists collected, including
    :mod:`paperz.chat.tools.figures` (lane F1's)."""
    from paperz.chat.tools import figures, library

    return ToolRegistryImpl([*library.TOOLS, *figures.TOOLS], **kwargs)
