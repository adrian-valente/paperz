"""The chat tool registry and the library tools (sprint 7, lane C1).

:func:`build_tool_registry` returns the one :class:`~paperz.contracts.chat.ToolRegistry` the
harness and the MCP server share. Each tool module exposes ``TOOLS: list[ToolSpec[Any]]``;
:mod:`paperz.chat.tools.figures` is lane F1's (figure and table captions).
"""

from paperz.chat.tools.registry import ToolRegistryImpl, build_tool_registry

__all__ = ["ToolRegistryImpl", "build_tool_registry"]
