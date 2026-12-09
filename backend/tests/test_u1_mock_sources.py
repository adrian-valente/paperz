"""The mock-sources routes for URL-derived identifier resolution.

In synthetic mode (the E2E stack), a ``GET /works?filter=alternative-id:<PII>`` lookup (the
Elsevier PII resolution of :mod:`paperz.pipeline.resolve_url`) must be answered with exactly one
synthetic work whose DOI derives from the PII, so a pasted ``cell.com``/``sciencedirect.com`` URL
resolves end to end without a page fetch. The bibliographic title search keeps answering "no
match". Without ``--synthetic`` the alternative-id request is an ordinary miss (404), like any
unrecorded request.
"""

from paperz.devtools.mock_sources import (
    CROSSREF_HOST,
    SYNTHETIC_DOI_PREFIX,
    create_app,
    synthetic_crossref_pii_item,
)
from tests.test_mock_sources import asgi_client

PII = "S0959438817300429"
FILTER_URL = f"/_/{CROSSREF_HOST}/works?filter=alternative-id:{PII}&rows=2"
BIBLIO_URL = f"/_/{CROSSREF_HOST}/works?query.bibliographic=some+title+words&rows=5"


async def test_synthetic_alternative_id_lookup_returns_exactly_one_deterministic_item() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        first = await client.get(FILTER_URL)
        second = await client.get(FILTER_URL)
    assert first.status_code == 200
    assert first.json() == second.json()  # deterministic
    items = first.json()["message"]["items"]
    assert len(items) == 1  # unambiguous: the caller's accept rule passes
    assert items[0] == synthetic_crossref_pii_item(PII)
    assert items[0]["alternative-id"] == [PII]
    assert items[0]["DOI"].startswith(SYNTHETIC_DOI_PREFIX + "pii-")
    assert items[0]["title"]


async def test_synthetic_bibliographic_search_still_answers_no_match() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get(BIBLIO_URL)
    assert response.status_code == 200
    assert response.json()["message"]["items"] == []


async def test_without_synthetic_the_alternative_id_request_is_an_ordinary_miss() -> None:
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get(FILTER_URL)
        misses = await client.get("/misses")
    assert response.status_code == 404
    assert any(miss["path"] == "/works" and miss["query"] for miss in misses.json())
