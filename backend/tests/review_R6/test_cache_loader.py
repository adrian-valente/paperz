"""Review tests (R6): the S2 cache loader used at parse time must degrade gracefully, and the
LLM-check plumbing (chunking, malformed output, usage) must never decide wrongly.
"""

import json

import pytest

from paperz.contracts.fakes import InMemoryCacheRepo
from paperz.contracts.repos import CachedResponse
from paperz.contracts.sources import ExternalIds
from paperz.core.http import utcnow
from paperz.references.reconcile import s2_refs_from_cache


async def _cache_with(key: str, payload: object) -> InMemoryCacheRepo:
    cache = InMemoryCacheRepo()
    await cache.set(
        key,
        CachedResponse(
            status=200,
            body=json.dumps(payload),
            content_type="application/json",
            fetched_at=utcnow(),
        ),
        ttl_s=3600.0,
    )
    return cache


@pytest.mark.asyncio
async def test_cache_paper_entry_with_references() -> None:
    cache = await _cache_with(
        "s2:paper:arxiv:2601.00001",
        {
            "source": "s2",
            "ids": {
                "doi": None,
                "arxiv_id": "2601.00001",
                "s2_id": None,
                "pmid": None,
                "pmcid": None,
            },
            "title": "P",
            "references": [
                {
                    "ids": {
                        "doi": "10.1038/x",
                        "arxiv_id": None,
                        "s2_id": None,
                        "pmid": None,
                        "pmcid": None,
                    },
                    "title": "Ref",
                    "year": 2020,
                    "authors": [],
                    "raw": None,
                    "contexts": [],
                    "intents": [],
                    "is_influential": None,
                }
            ],
        },
    )
    refs = await s2_refs_from_cache(cache, ExternalIds(arxiv_id="2601.00001"))
    assert refs is not None and len(refs) == 1 and refs[0].title == "Ref"


@pytest.mark.asyncio
async def test_cache_refs_entry_list() -> None:
    cache = await _cache_with(
        "s2:refs:arxiv:2601.00001",
        [
            {
                "ids": {
                    "doi": "10.1038/y",
                    "arxiv_id": None,
                    "s2_id": None,
                    "pmid": None,
                    "pmcid": None,
                },
                "title": "Ref2",
                "year": None,
                "authors": [],
                "raw": None,
                "contexts": [],
                "intents": [],
                "is_influential": None,
            }
        ],
    )
    refs = await s2_refs_from_cache(cache, ExternalIds(arxiv_id="2601.00001"))
    assert refs is not None and len(refs) == 1 and refs[0].title == "Ref2"


@pytest.mark.asyncio
async def test_malformed_cache_payload_does_not_crash() -> None:
    """A corrupt/hand-edited cache row must degrade to the edge fallback (None), not crash the
    parse step with a ValidationError."""
    cache = await _cache_with("s2:paper:arxiv:2601.00001", {"error": "not a paper"})
    refs = await s2_refs_from_cache(cache, ExternalIds(arxiv_id="2601.00001"))
    assert refs is None


@pytest.mark.asyncio
async def test_null_cache_payload_falls_back() -> None:
    cache = await _cache_with("s2:paper:arxiv:2601.00001", None)
    refs = await s2_refs_from_cache(cache, ExternalIds(arxiv_id="2601.00001"))
    assert refs is None
