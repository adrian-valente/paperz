"""Adversarial review tests for T44 — the API layer: the query-embedding failure modes with the
REAL LLM client (no API key configured: LlmError before any network), admin-only backfill,
backfill idempotency/semantics, NUL bytes at the HTTP layer, and scope equivalence with
GET /papers."""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.api.search import get_llm_client
from paperz.auth.deps import current_user
from paperz.contracts.auth import AuthenticatedUser
from paperz.contracts.domain import PaperStatus, PdfStatus, UserRole
from paperz.contracts.llm import LlmError
from paperz.core.db import get_session
from paperz.core.settings import Settings
from paperz.main import create_app
from paperz.models.queue import QueueItem
from paperz.models.users import User
from paperz.search import engine as search_engine
from tests.test_api_support import TEST_USER
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_t44_support import StaticEmbedLlm, make_paper

pytestmark = pytest.mark.db

SEARCH_PATH = "/api/v1/search"
PAPERS_PATH = "/api/v1/papers"
BACKFILL_PATH = "/api/v1/admin/search/embeddings"

NON_ADMIN = AuthenticatedUser(
    id=uuid.uuid4(),
    email="bob@example.com",
    name="Bob",
    role=UserRole.MEMBER,
    via="token",
)


@pytest.fixture
async def no_key_app(tmp_path: Path) -> AsyncIterator[FastAPI]:
    """An app whose settings have NO LLM key and no api_base — the real ``get_llm_client``
    dependency is used (no override), so ``embed`` must fail with ``LlmError`` before any
    network call."""
    application = create_app(
        Settings(env="test", blob_dir=tmp_path / "blobs", mistral_api_key=None, llm_api_base=None)
    )
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture
async def no_key_client(no_key_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=no_key_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture
async def no_key_db(no_key_app: FastAPI) -> AsyncIterator[AsyncSession]:
    """The savepoint-wrapped session the routes use, plus the authed admin user row."""
    engine = no_key_app.state.engine
    async with engine.connect() as connection:
        transaction = await connection.begin()
        session = AsyncSession(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

        async def override_get_session() -> AsyncIterator[AsyncSession]:
            yield session

        no_key_app.dependency_overrides[get_session] = override_get_session
        no_key_app.dependency_overrides[current_user] = lambda: TEST_USER
        try:
            session.add(
                User(
                    id=TEST_USER.id,
                    email=TEST_USER.email,
                    password_hash="not-a-real-hash",
                    name=TEST_USER.name,
                    role=TEST_USER.role,
                )
            )
            await session.flush()
            yield session
        finally:
            no_key_app.dependency_overrides.pop(get_session, None)
            no_key_app.dependency_overrides.pop(current_user, None)
            await session.close()
            await transaction.rollback()


# --------------------------------------------------------------------- no API key, real client


async def test_semantic_without_api_key_is_503_not_500(
    no_key_client: httpx.AsyncClient, no_key_db: AsyncSession
) -> None:
    await make_paper(no_key_db, title="Attention", abstract="About attention.")
    response = await no_key_client.get(SEARCH_PATH, params={"q": "attention", "mode": "semantic"})
    assert response.status_code == 503, response.text
    assert "embedding" in response.json()["detail"]


async def test_hybrid_without_api_key_degrades_to_fulltext(
    no_key_client: httpx.AsyncClient, no_key_db: AsyncSession
) -> None:
    paper = await make_paper(no_key_db, title="Attention", abstract="About attention.")
    response = await no_key_client.get(SEARCH_PATH, params={"q": "attention", "mode": "hybrid"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["mode_used"] == "fulltext"
    assert body["degraded"] is not None
    assert any(r["paper"]["id"] == str(paper.id) for r in body["results"])


async def test_fulltext_without_api_key_works_and_the_client_is_cached_on_app_state(
    no_key_client: httpx.AsyncClient, no_key_app: FastAPI, no_key_db: AsyncSession
) -> None:
    await make_paper(no_key_db, title="Attention", abstract="About attention.")
    for _ in range(2):
        response = await no_key_client.get(
            SEARCH_PATH, params={"q": "attention", "mode": "fulltext"}
        )
        assert response.status_code == 200
        assert response.json()["degraded"] is None
    client = getattr(no_key_app.state, "llm_client", None)
    assert client is not None  # built once, cached on app.state
    first = client
    await no_key_client.get(SEARCH_PATH, params={"q": "attention", "mode": "fulltext"})
    assert no_key_app.state.llm_client is first  # same object reused


# --------------------------------------------------------------------- API-level odd inputs


async def test_nul_byte_query_at_the_api_is_not_a_500(
    authed: None, api_app: FastAPI, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    api_app.dependency_overrides[get_llm_client] = lambda: StaticEmbedLlm()
    try:
        await make_paper(db, title="Attention", abstract="About attention.")
        response = await client.get(SEARCH_PATH, params={"q": "att\x00ention", "mode": "fulltext"})
        assert response.status_code in (200, 422), (response.status_code, response.text)
        if response.status_code == 200:
            assert response.json()["total"] in (0, 1)
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)


async def test_parameter_bounds_are_enforced(
    authed: None, api_app: FastAPI, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    api_app.dependency_overrides[get_llm_client] = lambda: StaticEmbedLlm()
    try:
        param_sets: list[dict[str, Any]] = [
            {"q": "a", "limit": 0},
            {"q": "a", "limit": 51},
            {"q": "a", "offset": -1},
            {"q": "a", "year_from": 999},
            {"q": "a", "year_to": 3001},
            {"q": ""},
            {"q": "a", "mode": "bogus"},
            {"q": "a", "scope": "bogus"},
        ]
        for params in param_sets:
            response = await client.get(SEARCH_PATH, params=params)
            assert response.status_code == 422, (params, response.status_code)
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)


# --------------------------------------------------------------------- embedding failure modes


class _ErrorLlm(StaticEmbedLlm):
    """A fake whose embed raises a permanent ``LlmError`` (not ``LlmUnavailable``)."""

    async def embed(self, texts: Any, *, paper_id: Any = None) -> Any:
        raise LlmError("permanent provider failure (400)")


async def test_hybrid_degrades_on_llm_error_and_semantic_503s(
    authed: None, api_app: FastAPI, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    api_app.dependency_overrides[get_llm_client] = lambda: _ErrorLlm()
    try:
        await make_paper(db, title="Attention", abstract="About attention.")
        r = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "hybrid"})
        assert r.status_code == 200 and r.json()["mode_used"] == "fulltext" and r.json()["degraded"]
        r = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "semantic"})
        assert r.status_code == 503
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)


async def test_semantic_timeout_is_503(
    authed: None,
    api_app: FastAPI,
    db: AsyncSession,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = StaticEmbedLlm(delay_s=5.0)
    api_app.dependency_overrides[get_llm_client] = lambda: fake
    monkeypatch.setattr(search_engine, "QUERY_EMBEDDING_TIMEOUT_S", 0.2)
    try:
        await make_paper(db, title="Attention", abstract="About attention.")
        r = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "semantic"})
        assert r.status_code == 503, r.text
        # The cancelled embed must not leave a broken task behind: a following search works.
        fake.delay_s = 0.0
        r = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "semantic"})
        assert r.status_code == 200
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)


# --------------------------------------------------------------------- backfill semantics


async def test_backfill_requires_admin(
    api_app: FastAPI, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    api_app.dependency_overrides[current_user] = lambda: NON_ADMIN
    try:
        db.add(
            User(
                id=NON_ADMIN.id,
                email=NON_ADMIN.email,
                password_hash="x",
                name=NON_ADMIN.name,
                role=NON_ADMIN.role,
            )
        )
        await db.flush()
        response = await client.post(BACKFILL_PATH, json={"estimate_only": True})
        assert response.status_code == 403, response.text
    finally:
        api_app.dependency_overrides.pop(current_user, None)


async def test_backfill_default_body_estimates_only(
    authed: None, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    # Abstract-only (no PDF): the embed sub-step can serve it (integrator: the backfill leaves
    # out PDF-but-unparsed papers, which the analyze step skips).
    await make_paper(
        db,
        title="No embedding paper",
        abstract="About attention.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    response = await client.post(BACKFILL_PATH, json={})
    assert response.status_code == 200
    body = response.json()
    assert body["estimate_only"] is True and body["enqueued"] is None
    assert body["papers"] >= 1
    assert (await db.execute(select(QueueItem.id))).scalars().all() == []


async def test_backfill_skips_papers_with_an_open_item_but_counts_them(
    authed: None, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    from paperz.contracts.domain import QueueItemKind, QueueItemState
    from paperz.contracts.pipeline import StepName

    # Abstract-only papers (no PDF): the embed sub-step can serve them.
    stale1 = await make_paper(
        db,
        title="Stale one",
        abstract="About attention.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    stale2 = await make_paper(
        db,
        title="Stale two",
        abstract="About attention.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    db.add(
        QueueItem(
            id=uuid.uuid4(),
            paper_id=stale1.id,
            kind=QueueItemKind.REPROCESS,
            state=QueueItemState.QUEUED,
            priority=80,
            depth=0,
            steps=[StepName.ANALYZE],
            analysis_substeps=None,
        )
    )
    await db.flush()
    response = await client.post(BACKFILL_PATH, json={"estimate_only": False})
    assert response.status_code == 200
    body = response.json()
    assert body["papers"] == 2  # the estimate covers both stale papers
    assert body["enqueued"] == 1  # but the one with an open item is skipped
    items = (await db.execute(select(QueueItem))).scalars().all()
    new_items = [
        i
        for i in items
        if i.state == QueueItemState.QUEUED
        and i.kind == QueueItemKind.REPROCESS
        and i.enqueued_by == TEST_USER.id
    ]
    assert {i.paper_id for i in new_items} == {stale2.id}


# --------------------------------------------------------------------- scope equivalence


async def test_scope_library_matches_get_papers_default(
    authed: None, api_app: FastAPI, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    """``scope=library`` must hide exactly the papers ``GET /papers`` hides by default."""
    api_app.dependency_overrides[get_llm_client] = lambda: StaticEmbedLlm()
    try:
        ready = await make_paper(
            db, title="Ready attention", abstract="About attention.", status=PaperStatus.READY
        )
        deep_stub = await make_paper(
            db,
            title="Deep stub attention",
            abstract="About attention.",
            status=PaperStatus.QUEUED,
            min_depth=9,
            pdf_status=PdfStatus.NOT_FOUND,
        )
        queued_with_item = await make_paper(
            db,
            title="Queued with item attention",
            abstract="About attention.",
            status=PaperStatus.QUEUED,
            min_depth=9,
            pdf_status=PdfStatus.NOT_FOUND,
        )
        from paperz.contracts.domain import QueueItemKind, QueueItemState
        from paperz.contracts.pipeline import StepName
        from paperz.models.queue import StepTiming

        db.add(
            QueueItem(
                id=uuid.uuid4(),
                paper_id=queued_with_item.id,
                kind=QueueItemKind.PROCESS,
                state=QueueItemState.QUEUED,
                priority=10,
                depth=9,
                steps=None,
                analysis_substeps=None,
            )
        )
        # It resolved once before being re-queued (R4: a resolved paper stays listed even
        # while its status is back to ``queued``).
        db.add(
            StepTiming(
                id=uuid.uuid4(),
                paper_id=queued_with_item.id,
                step=StepName.RESOLVE,
                duration_ms=5,
            )
        )
        await db.flush()

        papers_resp = await client.get(PAPERS_PATH, params={"limit": 100})
        assert papers_resp.status_code == 200
        listed = {item["id"] for item in papers_resp.json()["items"]}
        assert listed == {str(ready.id), str(queued_with_item.id)}  # deep stub hidden

        search_resp = await client.get(
            SEARCH_PATH, params={"q": "attention", "mode": "fulltext", "scope": "library"}
        )
        assert search_resp.status_code == 200
        searched = {r["paper"]["id"] for r in search_resp.json()["results"]}
        assert searched == listed  # identical paper set

        all_resp = await client.get(
            SEARCH_PATH, params={"q": "attention", "mode": "fulltext", "scope": "all"}
        )
        all_ids = {r["paper"]["id"] for r in all_resp.json()["results"]}
        assert all_ids == listed | {str(deep_stub.id)}
    finally:
        api_app.dependency_overrides.pop(get_llm_client, None)
