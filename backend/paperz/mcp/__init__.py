"""The paperz MCP server (sprint 7): the chat tool registry projected over MCP at
``/api/v1/mcp`` — see :mod:`paperz.mcp.server`.
"""

#: Where the MCP Streamable HTTP endpoint is mounted (outside the REST router; Caddy proxies
#: ``/api/*`` to the API unbuffered).
MCP_MOUNT_PATH = "/api/v1/mcp"

__all__ = ["MCP_MOUNT_PATH"]
