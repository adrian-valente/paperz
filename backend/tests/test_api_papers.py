"""Tests for the T8a papers stub routes: every stub returns 2xx with a body that validates
against its response model (the API contract), and 404/422 where applicable."""

import hashlib

import httpx

from paperz.api.papers import DEPTH2_PAPER_ID, REFERENCE_PAPER_ID, SEED_PAPER_ID, STUB_PAPER_ID
from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.schemas.papers import (
    AddPaperResponse,
    CitationDirection,
    CitationsResponse,
    CitationTargetKind,
    PaperDetail,
    PaperListResponse,
    PdfUploadResponse,
)


async def test_add_paper_returns_schema_valid_example(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/papers", json={"identifier": "10.48550/arxiv.1706.03762"})
    assert response.status_code == 200
    body = AddPaperResponse.model_validate(response.json())
    assert body.created is True
    assert body.paper.id == SEED_PAPER_ID
    assert body.paper.status is PaperStatus.READY


async def test_add_paper_rejects_empty_identifier(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/papers", json={"identifier": ""})
    assert response.status_code == 422


async def test_list_papers_validates_against_response_model(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/papers")
    assert response.status_code == 200
    body = PaperListResponse.model_validate(response.json())
    assert len(body.items) >= 3
    assert body.next_cursor is None
    for item in body.items:
        assert item.status is not None
        assert item.pdf_status is not None


async def test_list_papers_filters(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/papers", params={"status": "ready", "is_seed": "true"})
    assert response.status_code == 200
    body = PaperListResponse.model_validate(response.json())
    assert body.items
    assert all(item.status is PaperStatus.READY and item.is_seed for item in body.items)

    response = await client.get("/api/v1/papers", params={"pdf_status": "unknown"})
    body = PaperListResponse.model_validate(response.json())
    assert body.items
    assert all(item.pdf_status is PdfStatus.UNKNOWN for item in body.items)

    response = await client.get("/api/v1/papers", params={"year_from": 2020, "year_to": 2021})
    body = PaperListResponse.model_validate(response.json())
    assert body.items
    assert all(item.year is not None and 2020 <= item.year <= 2021 for item in body.items)

    response = await client.get("/api/v1/papers", params={"q": "attention"})
    body = PaperListResponse.model_validate(response.json())
    assert [item.id for item in body.items] == [SEED_PAPER_ID]


async def test_list_papers_cursor_pagination(client: httpx.AsyncClient) -> None:
    first = await client.get("/api/v1/papers", params={"limit": 2})
    assert first.status_code == 200
    first_body = PaperListResponse.model_validate(first.json())
    assert len(first_body.items) == 2
    assert first_body.next_cursor is not None

    second = await client.get(
        "/api/v1/papers", params={"limit": 2, "cursor": first_body.next_cursor}
    )
    assert second.status_code == 200
    second_body = PaperListResponse.model_validate(second.json())
    assert len(second_body.items) == 2
    assert {item.id for item in first_body.items}.isdisjoint(item.id for item in second_body.items)

    response = await client.get("/api/v1/papers", params={"cursor": "not-a-cursor"})
    assert response.status_code == 422


async def test_get_paper_detail(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/api/v1/papers/{SEED_PAPER_ID}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.ids.doi == "10.48550/arxiv.1706.03762"
    assert detail.field_sources["venue"] == "crossref"
    assert {a.kind for a in detail.artifacts} == {"landing_url", "pdf"}
    assert detail.queue is None  # the seed is ready, nothing in the queue
    assert detail.authors[0].name == "Ashish Vaswani"


async def test_get_paper_detail_includes_live_queue_status(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/api/v1/papers/{DEPTH2_PAPER_ID}")
    assert response.status_code == 200
    detail = PaperDetail.model_validate(response.json())
    assert detail.queue is not None
    assert detail.queue.state == "running"
    assert detail.queue.current_step == "pdf_search"
    assert detail.queue.started_at is not None


async def test_get_unknown_paper_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/papers/00000000-0000-4000-8000-000000000000")
    assert response.status_code == 404


async def test_citations_out_has_library_stub_and_unresolved(client: httpx.AsyncClient) -> None:
    response = await client.get(
        f"/api/v1/papers/{SEED_PAPER_ID}/citations", params={"direction": "out"}
    )
    assert response.status_code == 200
    body = CitationsResponse.model_validate(response.json())
    kinds = {edge.kind for edge in body.items}
    assert kinds == {
        CitationTargetKind.LIBRARY,
        CitationTargetKind.STUB,
        CitationTargetKind.UNRESOLVED,
    }
    by_kind = {edge.kind: edge for edge in body.items}
    library = by_kind[CitationTargetKind.LIBRARY].cited
    stub = by_kind[CitationTargetKind.STUB].cited
    assert library is not None and library.id == REFERENCE_PAPER_ID
    assert stub is not None and stub.id == STUB_PAPER_ID
    assert by_kind[CitationTargetKind.UNRESOLVED].cited is None
    assert by_kind[CitationTargetKind.UNRESOLVED].raw_reference is not None
    for edge in body.items:
        assert edge.citing.id == SEED_PAPER_ID


async def test_citations_in_lists_in_library_citers(client: httpx.AsyncClient) -> None:
    response = await client.get(
        f"/api/v1/papers/{SEED_PAPER_ID}/citations", params={"direction": "in"}
    )
    assert response.status_code == 200
    body = CitationsResponse.model_validate(response.json())
    assert len(body.items) == 1
    edge = body.items[0]
    assert edge.citing.id == DEPTH2_PAPER_ID
    assert edge.cited is not None and edge.cited.id == SEED_PAPER_ID


async def test_citations_default_direction_is_out(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/api/v1/papers/{SEED_PAPER_ID}/citations")
    assert response.status_code == 200
    body = CitationsResponse.model_validate(response.json())
    assert len(body.items) == 3
    assert CitationDirection.OUT.value == "out"


async def test_citations_reject_invalid_direction(client: httpx.AsyncClient) -> None:
    response = await client.get(
        f"/api/v1/papers/{SEED_PAPER_ID}/citations", params={"direction": "sideways"}
    )
    assert response.status_code == 422


async def test_citations_unknown_paper_is_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/v1/papers/00000000-0000-4000-8000-000000000000/citations")
    assert response.status_code == 404


async def test_upload_pdf_returns_schema_valid_response(client: httpx.AsyncClient) -> None:
    payload = b"%PDF-1.4 fake but plausible pdf bytes for the stub upload"
    response = await client.post(
        f"/api/v1/papers/{STUB_PAPER_ID}/pdf",
        files={"file": ("paper.pdf", payload, "application/pdf")},
    )
    assert response.status_code == 200
    body = PdfUploadResponse.model_validate(response.json())
    assert body.paper.pdf_status == "uploaded"
    assert body.artifact.kind == "pdf"
    assert body.artifact.sha256 == hashlib.sha256(payload).hexdigest()
    assert body.artifact.source == "upload"
    sha = body.artifact.sha256
    assert body.artifact.storage_key == f"pdf/{sha[:2]}/{sha[2:4]}/{sha}.pdf"


async def test_upload_pdf_unknown_paper_is_404(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/papers/00000000-0000-4000-8000-000000000000/pdf",
        files={"file": ("paper.pdf", b"%PDF-1.4", "application/pdf")},
    )
    assert response.status_code == 404
