import importlib
import inspect

import httpx
import pytest
from fastapi import APIRouter

from paperz.core.settings import Settings
from paperz.main import create_app


@pytest.mark.db
async def test_health_ok(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


async def test_health_reports_unreachable_database() -> None:
    settings = Settings(env="test", database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none")
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            response = await http.get("/api/v1/health")
    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unreachable"}


@pytest.mark.parametrize("module", ["auth", "users", "files", "papers", "queue", "events"])
def test_sprint_router_modules_exist(module: str) -> None:
    mod = importlib.import_module(f"paperz.api.{module}")
    assert isinstance(mod.router, APIRouter)
    source = inspect.getsource(importlib.import_module("paperz.api"))
    assert f"api_router.include_router({module}.router)" in source
