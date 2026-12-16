"""Bearer-token authentication for the MCP endpoint (``/api/v1/mcp``).

Only personal API tokens authenticate there (``Authorization: Bearer <token>``); the session
cookie is never accepted on this endpoint. The lookup reuses :mod:`paperz.auth.deps`: the SHA-256
digest of the presented token (``encode_api_token``) is matched against ``api_tokens.hash``, and
``last_used_at`` is touched best-effort on its own session. A missing, malformed or unknown token
— or a token whose user no longer exists — answers 401 with ``WWW-Authenticate: Bearer``.

The authenticated user is stashed in the ASGI scope (``MCP_USER_SCOPE_KEY``), so the MCP handlers
read the identity from the authentication, never from tool arguments (harness rule 2).

After authentication only POST is served: in stateless mode a GET would open an SSE stream that
never ends (and holds a connection), so other methods answer 405 with ``Allow: POST``.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from paperz.auth.deps import _touch_token_last_used, _user_for_api_token
from paperz.contracts.auth import AuthenticatedUser
from paperz.mcp import MCP_MOUNT_PATH

#: The ASGI scope key the wrapper sets to the authenticated user (an ``AuthenticatedUser``).
MCP_USER_SCOPE_KEY = "paperz.mcp.user"


def bearer_token(headers: Headers) -> str | None:
    """The raw token of an ``Authorization: Bearer <token>`` header, or ``None`` when the header
    is missing or not a well-formed Bearer header."""
    authorization = headers.get("authorization")
    if authorization is None:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def _unauthorized(detail: str) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
    async def respond(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            {"error": detail}, status_code=401, headers={"WWW-Authenticate": "Bearer"}
        )
        await response(scope, receive, send)

    return respond


class BearerAuthApp:
    """ASGI wrapper around the MCP app: authenticate, then hand the request through.

    ``paperz_app`` is the FastAPI application the wrapper is mounted in; it provides the session
    factory (``app.state.sessionmaker``) the token lookup runs on.
    """

    def __init__(self, app: ASGIApp, paperz_app: Any, *, user_scope_key: str = MCP_USER_SCOPE_KEY):
        self.app = app
        self.paperz_app = paperz_app
        self.user_scope_key = user_scope_key

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # The MCP sub-app is routed at "/" inside the mount: normalize the mount path (with or
        # without a trailing slash) so its single route matches.
        path = scope.get("path", "")
        if path in (MCP_MOUNT_PATH, MCP_MOUNT_PATH + "/"):
            scope = {
                **scope,
                "path": "/",
                "root_path": scope.get("root_path", "") + MCP_MOUNT_PATH,
            }
        token = bearer_token(Headers(scope=scope))
        if token is None:
            await _unauthorized("expected 'Authorization: Bearer <token>'")(scope, receive, send)
            return
        sessionmaker = self.paperz_app.state.sessionmaker
        async with sessionmaker() as session:
            user = await _user_for_api_token(session, token)
        if user is None:
            await _unauthorized("invalid or revoked API token")(scope, receive, send)
            return
        # Best-effort bookkeeping on its own session; never fails the request. ``Request.app``
        # resolves through scope["app"], which the mounting app set (setdefault for safety).
        scope.setdefault("app", self.paperz_app)
        await _touch_token_last_used(Request(scope), token)
        scope[self.user_scope_key] = AuthenticatedUser(
            id=user.id, email=user.email, name=user.name, role=user.role, via="token"
        )
        # Only POST is served (after authentication): in stateless mode a GET would open an SSE
        # stream that never ends and holds a connection, and DELETE has no session to terminate.
        if scope.get("method") != "POST":
            response = PlainTextResponse(
                "Method Not Allowed", status_code=405, headers={"Allow": "POST"}
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


__all__ = ["MCP_USER_SCOPE_KEY", "BearerAuthApp", "bearer_token"]
