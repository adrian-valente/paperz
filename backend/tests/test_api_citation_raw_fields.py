"""The citations API's ``raw_*`` fields (``GET /papers/{id}/citations``) — the stored
``citations.raw_*`` columns, and the read-time fallback that parses title/year/first author out
of ``raw_reference`` when the columns are NULL (rows not yet backfilled / re-parsed), so the API
is consistent for old rows too.

Runs against the per-worktree Postgres inside a rolled-back transaction (same fixtures as
``test_api_papers.py``).
"""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, PdfStatus
from paperz.models.papers import Citation, Paper
from paperz.schemas.papers import CitationsResponse, CitationTargetKind
from tests.test_api_support import api_app as api_app  # fixture re-export
from tests.test_api_support import authed as authed  # fixture re-export
from tests.test_api_support import client as client  # fixture re-export
from tests.test_api_support import db as db  # fixture re-export

pytestmark = pytest.mark.db

CLIP_RAW = (
    "Alec Radford, Jong Wook Kim, Ilya Sutskever. "
    "Learning transferable visual models from natural language supervision. (2021). "
    "International Conference on Machine Learning (ICML)"
)
CLIP_TITLE = "Learning transferable visual models from natural language supervision"
JUNK_RAW = "We provide examples of the pre-training tasks in the following"


async def _paper(db: AsyncSession, **kwargs: object) -> Paper:
    paper = Paper(**kwargs)
    db.add(paper)
    await db.flush()
    return paper


async def test_citations_raw_fields_stored_and_fallback(
    client: httpx.AsyncClient, authed: None, db: AsyncSession
) -> None:
    seed = await _paper(
        db,
        title="Attention Is All You Need",
        year=2017,
        status=PaperStatus.READY,
        pdf_status=PdfStatus.FOUND,
        in_library=True,
        doi="10.48550/arxiv.1706.03762",
    )
    cited = await _paper(
        db,
        title="Deep Residual Learning",
        year=2016,
        status=PaperStatus.READY,
        doi="10.1109/x",
        in_library=True,
    )
    # stored columns (as the pipeline / migration 0014 writes them)
    db.add(
        Citation(
            citing_id=seed.id,
            cited_id=None,
            raw_reference=CLIP_RAW,
            sources=["grobid"],
            raw_title=CLIP_TITLE,
            raw_year=2021,
            raw_authors="A. Radford, J. W. Kim et al.",
            raw_venue="ICML",
            raw_url="https://openreview.net/forum?id=abc123",
        )
    )
    # NULL columns: the API computes title/year/first author from raw_reference at read time
    db.add(
        Citation(
            citing_id=seed.id,
            cited_id=None,
            raw_reference=CLIP_RAW,
            sources=["s2"],
        )
    )
    # junk fragment, NULL columns: the parser yields no plausible title -> stays NULL
    db.add(Citation(citing_id=seed.id, cited_id=None, raw_reference=JUNK_RAW, sources=["s2"]))
    # resolved edge without raw_reference: all raw_* stay NULL
    db.add(Citation(citing_id=seed.id, cited_id=cited.id, sources=["s2"]))
    await db.flush()

    response = await client.get(f"/api/v1/papers/{seed.id}/citations", params={"direction": "out"})
    assert response.status_code == 200
    body = CitationsResponse.model_validate(response.json())
    assert len(body.items) == 4

    unresolved = [e for e in body.items if e.kind is CitationTargetKind.UNRESOLVED]
    assert len(unresolved) == 3
    with_url = next(e for e in unresolved if e.raw_url is not None)
    fallback = next(e for e in unresolved if e.raw_url is None and e.raw_title is not None)
    junk = next(e for e in unresolved if e.raw_title is None)

    # stored columns win over the fallback
    assert with_url.raw_title == CLIP_TITLE
    assert with_url.raw_year == 2021
    assert with_url.raw_authors == "A. Radford, J. W. Kim et al."
    assert with_url.raw_venue == "ICML"
    assert with_url.raw_url == "https://openreview.net/forum?id=abc123"

    # read-time fallback from raw_reference with the same parser
    assert fallback.raw_reference == CLIP_RAW
    assert fallback.raw_title == CLIP_TITLE
    assert fallback.raw_year == 2021
    assert fallback.raw_authors == "A. Radford"
    assert fallback.raw_venue is None
    assert fallback.raw_url is None

    # junk fragment: no plausible title, nothing fabricated
    assert junk.raw_reference == JUNK_RAW
    assert junk.raw_title is None
    assert junk.raw_year is None
    assert junk.raw_authors is None

    # resolved edge: cited paper set, raw_* NULL (no raw_reference to fall back to)
    resolved = next(e for e in body.items if e.kind is CitationTargetKind.LIBRARY)
    assert resolved.cited is not None and resolved.cited.id == cited.id
    assert resolved.raw_reference is None
    assert resolved.raw_title is None and resolved.raw_url is None
