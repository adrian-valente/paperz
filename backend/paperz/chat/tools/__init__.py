"""The chat tool registry and the library tools (sprint 7, lane C1).

:func:`build_tool_registry` returns the one :class:`~paperz.contracts.chat.ToolRegistry` the
harness and the MCP server share. Each tool module exposes ``TOOLS: list[ToolSpec[Any]]``;
:mod:`paperz.chat.tools.figures` is lane F1's (figure and table captions).
"""

from paperz.contracts.chat import ToolRegistry


def build_tool_registry() -> ToolRegistry:
    """The registry of every library tool. Implemented by lane C1."""
    raise NotImplementedError("the tool registry is implemented by sprint 7 lane C1")
