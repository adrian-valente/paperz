"""FastAPI application factory. Run with ``uvicorn paperz.main:app``."""

import asyncio
import functools
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.routing import Route

from paperz.api import api_router
from paperz.api.events import EventHub
from paperz.contracts.chat import ChatHarness
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos
from paperz.mcp import MCP_MOUNT_PATH
from paperz.mcp.rate_limit import MCP_RATE_LIMIT_PER_MINUTE
from paperz.mcp.server import PaperzMcpServer, build_mcp_app

logger = logging.getLogger(__name__)


async def _run_mcp_session_manager(
    mcp_server: PaperzMcpServer, started: asyncio.Event, stop: asyncio.Event
) -> None:
    """Run the SDK session manager for the app's lifetime, in one task.

    A mounted sub-app's lifespan does not run under FastAPI, so paperz's own lifespan runs it
    here; the anyio task group inside ``run()`` must be entered and exited in the same task,
    which is why this runs as a dedicated task instead of around the ``yield``.
    """
    async with mcp_server.server.session_manager.run():
        started.set()
        await stop.wait()


def _log_mcp_task_crash(task: asyncio.Task[None], *, started: asyncio.Event) -> None:
    """Log a session-manager task that died after startup (until restart, MCP requests fail).

    A task that dies before ``started`` is set never got the app up: the startup path raises
    that error itself, so it is not logged again here.
    """
    if task.cancelled() or not started.is_set():
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "MCP session manager crashed; /api/v1/mcp will fail until the app restarts",
            exc_info=exc,
        )


def create_app(
    settings: Settings | None = None, *, mcp_rate_limit_per_minute: int = MCP_RATE_LIMIT_PER_MINUTE
) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        app.state.settings = settings
        app.state.engine = engine
        app.state.sessionmaker = create_sessionmaker(engine)
        # Shared app services: the blob store, the Postgres source repos (the API only needs
        # the circuit breaker for the queue overview's paused sources) and the
        # LISTEN/NOTIFY -> SSE hub for GET /events.
        app.state.blob_store = create_blob_store(settings)
        _cache, _rate_limiter, breaker = build_pg_repos(app.state.sessionmaker)
        app.state.breaker = breaker
        hub = EventHub(settings.database_url)
        await hub.start()
        app.state.event_hub = hub
        mcp_server: PaperzMcpServer | None = getattr(app.state, "mcp_server", None)
        mcp_task: asyncio.Task[None] | None = None
        stop: asyncio.Event | None = None
        try:
            if mcp_server is not None:
                started = asyncio.Event()
                stop = asyncio.Event()
                mcp_task = asyncio.create_task(_run_mcp_session_manager(mcp_server, started, stop))
                mcp_task.add_done_callback(functools.partial(_log_mcp_task_crash, started=started))
                app.state.mcp_task = mcp_task
                # Start the session manager, but fail fast (with its error) if the task dies
                # before reporting started — instead of hanging on started.wait() forever.
                started_waiter = asyncio.create_task(started.wait())
                try:
                    await asyncio.wait(
                        {mcp_task, started_waiter}, return_when=asyncio.FIRST_COMPLETED
                    )
                finally:
                    started_waiter.cancel()
                if mcp_task.done():
                    mcp_task.result()  # raises the startup failure
            yield
        finally:
            # Stop the MCP session manager first (its handlers use the engine), then the chat
            # harness (built lazily, never at startup: on shutdown it cancels the running turns,
            # which are stored as ``cancelled``). Always stop the hub and dispose the engine.
            try:
                if mcp_task is not None and stop is not None:
                    stop.set()
                    try:
                        await mcp_task
                    except Exception:
                        logger.exception("MCP session manager stopped with an error")
            finally:
                try:
                    harness: ChatHarness | None = getattr(app.state, "chat_harness", None)
                    if harness is not None:
                        await harness.aclose()
                finally:
                    await hub.stop()
                    await engine.dispose()

    app = FastAPI(title="paperz", version="0.1.0", lifespan=lifespan)
    app.include_router(api_router, prefix="/api/v1")
    # The MCP server (Streamable HTTP) at /api/v1/mcp, outside the REST router. Registered as
    # raw routes (not app.mount) so the exact mount path answers directly — a Mount would
    # redirect /api/v1/mcp to /api/v1/mcp/ — and the auth wrapper normalizes the path for the
    # MCP sub-app's single "/" route.
    mcp = build_mcp_app(app, settings, rate_limit_per_minute=mcp_rate_limit_per_minute)
    app.state.mcp_server = mcp
    app.router.routes.append(Route(MCP_MOUNT_PATH, endpoint=mcp.asgi_app))
    app.router.routes.append(Route(MCP_MOUNT_PATH + "/{path:path}", endpoint=mcp.asgi_app))
    return app


app = create_app()
