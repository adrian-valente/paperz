"""FastAPI application factory. Run with ``uvicorn paperz.main:app``."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from paperz.api import api_router
from paperz.api.events import EventHub
from paperz.contracts.chat import ChatHarness
from paperz.core.blobstore import create_blob_store
from paperz.core.db import create_engine, create_sessionmaker
from paperz.core.settings import Settings, get_settings
from paperz.core.source_repos import build_pg_repos


def create_app(settings: Settings | None = None) -> FastAPI:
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
        try:
            yield
        finally:
            # The chat harness is built lazily (never at startup); on shutdown cancel the running
            # turns, which are stored as ``cancelled``. Always stop the hub and dispose the engine.
            try:
                harness: ChatHarness | None = getattr(app.state, "chat_harness", None)
                if harness is not None:
                    await harness.aclose()
            finally:
                await hub.stop()
                await engine.dispose()

    app = FastAPI(title="paperz", version="0.1.0", lifespan=lifespan)
    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
