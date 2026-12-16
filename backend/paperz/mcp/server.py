"""The paperz MCP server (sprint 7, lane C5): the chat tool registry projected over MCP.

The same registry the chat harness uses (:func:`paperz.chat.tools.build_tool_registry`) is
projected one-to-one onto MCP tools: one tool per ``registry.specs(ToolSurface.MCP)``, with the
same **flat** input schema the chat sends (``registry.chat_tools(ToolSurface.MCP)``) and
read-only annotations. Nothing is defined twice — the tools are registered through the low-level
server's ``tools/list`` and ``tools/call`` handlers (``MCPServer.add_tool`` cannot take a ready
JSON Schema), and every call goes through ``registry.execute`` with a :class:`ToolContext` whose
user comes from the Bearer authentication, never from the arguments.

- ``propose_note`` is not on the MCP surface, so it is neither listed nor callable.
- The transport is the SDK's Streamable HTTP, stateless (``stateless_http=True``), mounted at
  ``/api/v1/mcp`` outside the REST router; Caddy already proxies ``/api/*`` unbuffered.
- Transport security (DNS rebinding: allowed Host/Origin from ``Settings.mcp_allowed_hosts``) and
  the request-body limit stay on; a per-user rate limit (120 tool calls per minute, in process)
  answers over-limit calls with a ``rate_limited`` tool error.
- Authentication is the thin ASGI wrapper of :mod:`paperz.mcp.auth` (personal API tokens only),
  not the SDK's OAuth ``TokenVerifier``: static Bearer tokens are what Mistral Vibe and other
  desktop clients send, and no issuer URL exists for a self-hosted paperz.

Lifespan: a mounted sub-app's lifespan does not run under FastAPI, so paperz's own lifespan runs the
SDK's session manager (``server.session_manager.run()``) for the app's lifetime — see
:mod:`paperz.main`.
"""

import json
import logging
import math
import time
from collections.abc import Callable
from typing import Any, cast

from fastapi import FastAPI
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)
from starlette.requests import Request
from starlette.types import ASGIApp

from paperz.contracts.chat import (
    ChatScope,
    ToolContext,
    ToolRegistry,
    ToolSurface,
)
from paperz.contracts.llm import ChatLlmClient
from paperz.core.settings import Settings
from paperz.mcp import MCP_MOUNT_PATH
from paperz.mcp.auth import MCP_USER_SCOPE_KEY, BearerAuthApp
from paperz.mcp.rate_limit import MCP_RATE_LIMIT_PER_MINUTE, RateLimiter

logger = logging.getLogger(__name__)

#: Read-only annotations on every MCP tool: the surface exposes no writes.
READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)


def allowed_origins_for(hosts: list[str]) -> list[str]:
    """The Origin values that match the allowed hosts: for every allowed ``host`` (or
    ``host:*``) the http and https origins of that host, with any or no port. Duplicates are
    dropped, order preserved."""
    origins: list[str] = []
    for host in hosts:
        if host.endswith(":*"):
            candidates = [f"http://{host}", f"https://{host}"]
        else:
            candidates = [
                f"http://{host}",
                f"https://{host}",
                f"http://{host}:*",
                f"https://{host}:*",
            ]
        for origin in candidates:
            if origin not in origins:
                origins.append(origin)
    return origins


def retry_hint(retry_after: float) -> str:
    """The retry hint of a ``rate_limited`` error: whole seconds, never "0s" — at 120 calls per
    minute the next token is at most half a second away."""
    return f"Retry in {max(1, math.ceil(retry_after))}s, or slow down."


class PaperzMcpServer:
    """Owns the ``MCPServer``, its two handlers and the ASGI app mounted at ``/api/v1/mcp``.

    The registry and the LLM client are resolved lazily from the FastAPI app's state (the same
    lazily built client the chat uses, via :func:`paperz.api.search.get_llm_client`), so building
    the MCP app never loads the tool modules or litellm at API startup.
    """

    def __init__(
        self,
        paperz_app: FastAPI,
        settings: Settings,
        *,
        rate_limit_per_minute: int = MCP_RATE_LIMIT_PER_MINUTE,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.paperz_app = paperz_app
        self.settings = settings
        self.rate_limiter = RateLimiter(
            rate_limit_per_minute, 60.0, now=clock if clock is not None else time.monotonic
        )
        self._server = MCPServer(
            name="paperz",
            version="0.1.0",
            instructions=(
                "paperz: the user's research-paper library. Read-only tools over the library "
                "(search, read papers, references, the user's own notes and annotations). "
                "Authenticate with a personal API token as a Bearer header."
            ),
        )
        lowlevel = self._server._lowlevel_server
        lowlevel.add_request_handler("tools/list", PaginatedRequestParams, self._list_tools)
        lowlevel.add_request_handler("tools/call", CallToolRequestParams, self._call_tool)
        mcp_app = self._server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=settings.mcp_allowed_hosts,
                allowed_origins=allowed_origins_for(settings.mcp_allowed_hosts),
            ),
        )
        self.asgi_app: ASGIApp = BearerAuthApp(mcp_app, paperz_app)

    @property
    def server(self) -> MCPServer:
        """The underlying ``MCPServer`` (its ``session_manager`` runs in paperz's lifespan)."""
        return self._server

    def _registry(self) -> ToolRegistry:
        registry: ToolRegistry | None = getattr(self.paperz_app.state, "mcp_tool_registry", None)
        if registry is None:
            from paperz.chat.tools import build_tool_registry

            registry = build_tool_registry()
            self.paperz_app.state.mcp_tool_registry = registry
        return registry

    async def _llm(self, request: Request) -> ChatLlmClient:
        from paperz.api.search import get_llm_client

        # get_llm_client reads request.app.state; inside the MCP sub-app scope["app"] is the
        # sub-app, so present the paperz app instead.
        return cast(
            ChatLlmClient,
            await get_llm_client(Request({**request.scope, "app": self.paperz_app})),
        )

    async def _list_tools(
        self, ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        registry = self._registry()
        chat_tools = {tool.name: tool for tool in registry.chat_tools(ToolSurface.MCP)}
        tools = [
            Tool(
                name=spec.name,
                description=spec.description,
                input_schema=chat_tools[spec.name].parameters,
                annotations=READ_ONLY_ANNOTATIONS,
            )
            for spec in registry.specs(ToolSurface.MCP)
        ]
        return ListToolsResult(tools=tools)

    async def _call_tool(
        self, ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams
    ) -> CallToolResult:
        request = ctx.request
        user = request.scope.get(MCP_USER_SCOPE_KEY) if request is not None else None
        if user is None or request is None:
            return _error_result("unauthenticated", "no authenticated user on this request", None)
        retry_after = self.rate_limiter.check(user.id)
        if retry_after is not None:
            return _error_result(
                "rate_limited",
                f"rate limit of {self.rate_limiter.capacity:.0f} tool calls per minute reached",
                retry_hint(retry_after),
            )
        try:
            tool_ctx = ToolContext(
                user_id=user.id,
                scope=ChatScope.LIBRARY,
                scope_paper_id=None,
                sessionmaker=self.paperz_app.state.sessionmaker,
                llm=await self._llm(cast(Request, request)),
                surface=ToolSurface.MCP,
                conversation_id=None,
                propose=None,
            )
            result = await self._registry().execute(
                tool_ctx, params.name, json.dumps(params.arguments or {})
            )
        except Exception:
            # An infrastructure failure outside the registry (e.g. building the LLM client):
            # logged with its detail, answered as a generic tool error — the exception text
            # never reaches the client.
            logger.exception("mcp tool %s failed unexpectedly", params.name)
            return _error_result(
                "tool_failed",
                f"{params.name} failed unexpectedly",
                "Try again with different arguments, or answer without this tool.",
            )
        if result.error is not None:
            payload = {"error": result.error.model_dump(mode="json")}
            return CallToolResult(
                isError=True,
                content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
                structuredContent=payload,
            )
        payload = result.content
        return CallToolResult(
            content=[TextContent(text=json.dumps(payload, ensure_ascii=False, default=str))],
            structuredContent=payload,
        )


def _error_result(code: str, message: str, hint: str | None) -> CallToolResult:
    payload = {"error": {"code": code, "message": message, "hint": hint}}
    return CallToolResult(
        isError=True,
        content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
        structuredContent=payload,
    )


def build_mcp_app(
    paperz_app: FastAPI,
    settings: Settings,
    *,
    rate_limit_per_minute: int = MCP_RATE_LIMIT_PER_MINUTE,
    clock: Callable[[], float] | None = None,
) -> PaperzMcpServer:
    """Build the MCP server projection of the tool registry, wrapped in Bearer auth."""
    return PaperzMcpServer(
        paperz_app, settings, rate_limit_per_minute=rate_limit_per_minute, clock=clock
    )


__all__ = [
    "MCP_MOUNT_PATH",
    "PaperzMcpServer",
    "allowed_origins_for",
    "build_mcp_app",
    "retry_hint",
]
