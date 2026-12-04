"""T44: the search API — ``GET /search`` (contract of T40, implemented here) and the embedding
backfill ``POST /admin/search/embeddings`` (planning/2026-12-04-sprint-4.md T44).

Same fixtures as ``test_api_support``: the app with ``current_user`` overridden, the savepoint
``db`` session the routes also use, and the LLM dependency
(:func:`paperz.api.search.get_llm_client`) overridden with a controllable fake — the query
embedding never touches a real provider.
"""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.api.search import get_llm_client
from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import PaperStatus, PdfStatus, QueueItemKind, SectionKind
from paperz.contracts.pipeline import StepName
from paperz.models.analysis import PaperSection, PaperText
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.search import engine as search_engine
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export
from tests.test_t44_support import (
    StaticEmbedLlm,
    make_chunk,
    make_paper,
    refresh_chunk_tsv,
    unit,
)

pytestmark = pytest.mark.db

SEARCH_PATH = "/api/v1/search"
BACKFILL_PATH = "/api/v1/admin/search/embeddings"


@pytest.fixture
def fake_llm(api_app: FastAPI) -> Iterator[StaticEmbedLlm]:
    """Override the app's LLM client dependency with a fake whose embed returns unit(0)."""
    llm = StaticEmbedLlm(unit(0))
    api_app.dependency_overrides[get_llm_client] = lambda: llm
    yield llm
    api_app.dependency_overrides.pop(get_llm_client, None)


async def _seed(db: AsyncSession) -> dict[str, Any]:
    current = await make_paper(
        db,
        title="Attention is all you need",
        abstract="We propose the Transformer, a paper about attention.",
        year=2017,
        embedding=unit(0),
    )
    other = await make_paper(
        db,
        title="Graph neural networks",
        abstract="A paper about graph models.",
        year=2019,
        embedding=unit(1),
    )
    chunk = await make_chunk(
        db,
        current,
        text="Multi-head attention over the input sequence.",
        ordinal=0,
        page_from=1,
        page_to=2,
        embedding=unit(0),
    )
    await refresh_chunk_tsv(db, current.id)
    await refresh_chunk_tsv(db, other.id)
    return {"current": current, "other": other, "chunk": chunk}


# --------------------------------------------------------------------------- auth & validation
# ---------------------------------------------------------------------------


async def test_search_and_backfill_require_auth(client: httpx.AsyncClient) -> None:
    assert (await client.get(SEARCH_PATH, params={"q": "attention"})).status_code == 401
    assert (await client.post(BACKFILL_PATH, json={"estimate_only": True})).status_code == 401


async def test_citation_type_without_cites_is_422(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    response = await client.get(
        SEARCH_PATH, params={"q": "attention", "citation_type": "uses_data"}
    )
    assert response.status_code == 422
    assert "cites" in response.json()["detail"]


async def test_query_longer_than_max_chars_is_422(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    response = await client.get(SEARCH_PATH, params={"q": "x" * 301})
    assert response.status_code == 422


# --------------------------------------------------------------------------- GET /search
# ---------------------------------------------------------------------------


async def test_hybrid_search_via_api(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    seeded = await _seed(db)
    response = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "hybrid"})
    assert response.status_code == 200
    body = response.json()
    assert body["mode_used"] == "hybrid" and body["degraded"] is None
    assert body["total"] >= 1 and body["limit"] == 20 and body["offset"] == 0
    first = body["results"][0]
    assert first["paper"]["id"] == str(seeded["current"].id)
    assert first["matched_by"] == ["fulltext", "semantic"]
    assert first["score"] > 0
    passage = first["passages"][0]
    assert passage["kind"] == "chunk"
    assert passage["chunk_id"] == str(seeded["chunk"].id)
    assert (passage["page_from"], passage["page_to"]) == (1, 2)
    assert any(seg["match"] and "attention" in seg["text"] for seg in passage["snippet"])
    # The paper part is the library-row shape.
    assert first["paper"]["title"] == "Attention is all you need"
    assert "authors" in first["paper"] and "status" in first["paper"]


async def test_fulltext_mode_never_embeds(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed(db)
    response = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "fulltext"})
    assert response.status_code == 200
    assert response.json()["mode_used"] == "fulltext"
    assert fake_llm.embedded == []


async def test_semantic_mode_uses_vectors(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    seeded = await _seed(db)
    response = await client.get(SEARCH_PATH, params={"q": "anything", "mode": "semantic"})
    assert response.status_code == 200
    body = response.json()
    assert body["mode_used"] == "semantic" and body["degraded"] is None
    assert body["results"][0]["paper"]["id"] == str(seeded["current"].id)
    assert body["results"][0]["matched_by"] == ["semantic"]


async def test_hybrid_falls_back_to_fulltext_on_llm_unavailable(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    seeded = await _seed(db)
    fake_llm.unavailable = 1
    response = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "hybrid"})
    assert response.status_code == 200
    body = response.json()
    assert body["mode_used"] == "fulltext"
    assert body["degraded"] is not None and "full-text" in body["degraded"]
    # Full-text results are still there.
    assert any(r["paper"]["id"] == str(seeded["current"].id) for r in body["results"])


async def test_hybrid_falls_back_to_fulltext_on_timeout(
    authed: None,
    fake_llm: StaticEmbedLlm,
    db: AsyncSession,
    client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed(db)
    fake_llm.delay_s = 5.0
    # Shrink the budget for the test (the contract value is 3 s).
    monkeypatch.setattr(search_engine, "QUERY_EMBEDDING_TIMEOUT_S", 0.2)
    response = await client.get(SEARCH_PATH, params={"q": "attention", "mode": "hybrid"})
    assert response.status_code == 200
    body = response.json()
    assert body["mode_used"] == "fulltext" and body["degraded"] is not None
    assert body["results"]  # full-text results still returned


async def test_semantic_answers_503_when_the_embedding_is_unavailable(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed(db)
    fake_llm.unavailable = 1
    response = await client.get(SEARCH_PATH, params={"q": "anything", "mode": "semantic"})
    assert response.status_code == 503
    detail = response.json()["detail"]
    assert "semantic" in detail and "embedding" in detail


async def test_search_with_odd_query_returns_empty_results(
    authed: None, fake_llm: StaticEmbedLlm, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed(db)
    response = await client.get(SEARCH_PATH, params={"q": '"', "mode": "fulltext"})
    assert response.status_code == 200
    assert response.json()["results"] == [] and response.json()["total"] == 0


# ------------------------------------------------ POST /admin/search/embeddings
# ---------------------------------------------------------------------------


async def _mark_parsed(db: AsyncSession, paper: Paper) -> None:
    """Give ``paper`` parsed text with one body section, like a real analyzed paper (the analyze
    step, and so the embed backfill, skips papers with a PDF but no parsed body)."""
    db.add(PaperText(paper_id=paper.id, tei_storage_key=f"tei/{paper.id}.xml"))
    db.add(PaperSection(paper_id=paper.id, ordinal=0, kind=SectionKind.INTRO, text="Introduction."))
    await db.flush()


async def _seed_backfill(db: AsyncSession) -> dict[str, Any]:
    """One current paper, one needs_pdf paper without an embedding, one parsed paper with a stale
    model, one parsed paper with a chunk that has no embedding, and one unexplored stub (out of
    scope)."""
    current = await make_paper(
        db, title="Current", abstract="A paper about attention.", embedding=unit(0)
    )
    needs_pdf = await make_paper(
        db,
        title="Paywalled",
        abstract="A paper about attention without a PDF.",
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    stale_model = await make_paper(
        db,
        title="Old model",
        abstract="A paper about attention.",
        embedding=unit(1),
        embedding_model="some/old-model",
    )
    await _mark_parsed(db, stale_model)
    parsed = await make_paper(
        db, title="Parsed", abstract="A paper about attention with text.", embedding=unit(2)
    )
    await _mark_parsed(db, parsed)
    await make_chunk(db, parsed, text="A chunk about attention without a vector.", ordinal=0)
    await refresh_chunk_tsv(db, parsed.id)
    stub = await make_paper(
        db,
        title="Stub",
        abstract="A paper about attention, unexplored.",
        status=PaperStatus.QUEUED,
        min_depth=5,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    return {
        "current": current,
        "needs_pdf": needs_pdf,
        "stale_model": stale_model,
        "parsed": parsed,
        "stub": stub,
    }


async def test_backfill_estimate_counts_only_stale_library_papers(
    authed: None, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed_backfill(db)
    response = await client.post(BACKFILL_PATH, json={"estimate_only": True})
    assert response.status_code == 200
    body = response.json()
    assert body["estimate_only"] is True
    # current is current; the stub is out of the library scope; the other three are stale.
    assert body["papers"] == 3
    assert body["enqueued"] is None
    assert body["estimated_calls"] == 3
    assert body["estimated_tokens"] > 0
    assert body["basis"] is not None
    assert body["estimated_cost_usd"] is not None and body["estimated_cost_usd"] >= 0


async def test_backfill_enqueue_matches_the_estimate(
    authed: None, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed_backfill(db)
    estimate = await client.post(BACKFILL_PATH, json={"estimate_only": True})
    assert estimate.status_code == 200
    response = await client.post(BACKFILL_PATH, json={"estimate_only": False})
    assert response.status_code == 200
    body = response.json()
    assert body["estimate_only"] is False
    assert body["papers"] == estimate.json()["papers"]
    assert body["enqueued"] == body["papers"] == 3
    items = (await db.execute(select(QueueItem).order_by(QueueItem.enqueued_at))).scalars().all()
    assert len(items) == 3
    for item in items:
        assert item.kind is QueueItemKind.REPROCESS
        assert item.steps == [StepName.ANALYZE]
        assert item.analysis_substeps == [AnalysisSubstepName.EMBED]
    # A second run skips papers that already have an open item.
    again = await client.post(BACKFILL_PATH, json={"estimate_only": False})
    assert again.json()["enqueued"] == 0


async def test_backfill_estimate_only_enqueues_nothing(
    authed: None, db: AsyncSession, client: httpx.AsyncClient
) -> None:
    await _seed_backfill(db)
    response = await client.post(BACKFILL_PATH, json={"estimate_only": True})
    assert response.status_code == 200
    assert (await db.execute(select(QueueItem.id))).scalars().all() == []
