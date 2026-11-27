"""B1 review: resolve-step semantics (database tests, respx for S2).

Checks from the brief: elided (null) embedded references must not silently store a paper with
zero citations (sprint 1 fell back to GET /paper/{id}/references); fill-ins must still run for
fields missing after S2 (e.g. PubMed for a PMID-only paper without abstract); resolve re-runs
must be idempotent and served from the per-identifier cache.
"""

import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import FakeSourceClient, RecordingEnqueuer, RecordingPublisher
from paperz.contracts.pipeline import StepContext
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    SourcePaper,
)
from paperz.core.settings import Settings
from paperz.models.papers import Citation, Paper
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources.semantic_scholar import BATCH_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources

pytestmark = pytest.mark.db

S2_BASE = "https://api.semanticscholar.org/graph/v1"
BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"
S2_HOST = "api.semanticscholar.org"

SEED_DOI = "10.5555/rev-seed"
SEED_S2 = "d" * 40


def make_ctx(session: AsyncSession, paper_id: uuid.UUID, *, depth: int = 0) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=depth,
        exploration_run_id=None,
        session=session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )


def seed_obj(references: Any) -> dict[str, Any]:
    return {
        "paperId": SEED_S2,
        "externalIds": {"DOI": SEED_DOI},
        "title": "Review seed",
        "authors": [{"name": "Seed Author", "authorId": "7"}],
        "year": 2024,
        "venue": "Venue",
        "abstract": "Seed abstract",
        "url": f"https://www.semanticscholar.org/paper/{SEED_S2}",
        "referenceCount": 1 if references else 0,
        "openAccessPdf": {"url": f"https://oa.example.com/{SEED_S2}.pdf", "license": "cc-by"},
        "references": references,
    }


async def test_elided_references_fall_back_to_the_references_endpoint(
    db_session: AsyncSession, settings: Settings
) -> None:
    """The batch returns ``"references": null`` (elided). Sprint 1 behaviour: the reference list
    was fetched via ``GET /paper/{id}/references`` and stored. The step must make that fallback
    call (and store the citations) instead of storing zero citations."""
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()

    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache)
    seen: list[httpx.Request] = []

    def batch(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json=[seed_obj(None) if i == f"DOI:{SEED_DOI}" else None for i in body["ids"]],
            request=request,
        )

    from paperz.sources.semantic_scholar import REFERENCE_FIELDS

    refs_key = key_for(
        "GET",
        f"{S2_BASE}/paper/DOI:{SEED_DOI}/references?fields={REFERENCE_FIELDS}&limit=100&offset=0",
    )

    def refs(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "citedPaper": {
                            "paperId": "e" * 40,
                            "externalIds": {"DOI": "10.5555/rev-fb"},
                            "title": "Fallback ref",
                            "year": 2021,
                        },
                        "contexts": ["some context"],
                        "intents": ["background"],
                        "isInfluential": True,
                    }
                ]
            },
            request=request,
        )

    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch, refs_key: refs}):
        result = await ResolveStep(clients={SourceName.S2: s2}, settings=settings).run(
            make_ctx(db_session, paper.id)
        )
    assert result.outcome == "continue"
    refs_calls = [r for r in seen if r.url.host == S2_HOST and "/references" in r.url.path]
    assert len(refs_calls) == 1, (
        "elided (null) embedded references must trigger the GET /paper/{id}/references fallback; "
        f"got {len(refs_calls)} calls"
    )
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 1 and citations[0].cited_id is not None
    await h.aclose()


class _RecordingS2(FakeSourceClient):
    def __init__(self, papers: list[SourcePaper] | None = None) -> None:
        super().__init__(SourceName.S2, papers)
        self.batch_calls: list[list[Identifier]] = []

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        self.batch_calls.append(list(identifiers))
        return [self._papers.get(i) for i in identifiers]


async def test_pmid_paper_gets_pubmed_fillin_for_the_abstract(
    db_session: AsyncSession, settings: Settings
) -> None:
    """No fill-in regression: a PMID-only paper whose S2 record lacks the abstract must still be
    filled by PubMed (design §17 Q6), and the fill-in must be skipped when nothing is missing."""
    paper = Paper(pmid="12345678", status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    s2_record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(pmid="12345678", s2_id=f"{9:040x}"),
        title="Pmid paper",
        authors=[],
        year=2022,
        venue="J. Venue",
        landing_url="https://pubmed.ncbi.nlm.nih.gov/12345678/",
        # no abstract
    )
    pubmed = FakeSourceClient(
        SourceName.PUBMED,
        [
            SourcePaper(
                source=SourceName.PUBMED,
                ids=ExternalIds(pmid="12345678"),
                abstract="PubMed abstract",
            )
        ],
    )
    s2 = _RecordingS2([s2_record])
    result = await ResolveStep(
        clients={SourceName.S2: s2, SourceName.PUBMED: pubmed}, settings=settings
    ).run(make_ctx(db_session, paper.id))
    assert result.outcome == "continue"
    assert pubmed.calls and pubmed.calls[0][0] == "get_paper", "PubMed fill-in was skipped"
    row = (await db_session.execute(select(Paper).where(Paper.id == paper.id))).scalar_one()
    assert row.abstract == "PubMed abstract"
    assert row.pmid == "12345678"


async def test_resolve_rerun_is_idempotent_and_the_second_run_makes_no_s2_requests(
    db_session: AsyncSession, settings: Settings
) -> None:
    """Idempotency + cache: running resolve twice stores the same citations once, and the second
    run is served entirely from the per-identifier cache (no S2 HTTP at all)."""
    paper = Paper(doi=SEED_DOI, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()

    refs = [
        {
            "paperId": "f" * 40,
            "externalIds": {"DOI": "10.5555/rev-r1"},
            "title": "R1",
            "year": 2020,
        },
        {"paperId": "1" * 40, "externalIds": {"ArXiv": "2101.00002"}, "title": "R2", "year": 2021},
    ]
    h = Harness()
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache)
    seen: list[httpx.Request] = []

    def batch(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json=[seed_obj(refs) if i == f"DOI:{SEED_DOI}" else None for i in body["ids"]],
            request=request,
        )

    with mocked_sources([], extra={key_for("POST", BATCH_URL): batch}):
        await ResolveStep(clients={SourceName.S2: s2}, settings=settings).run(
            make_ctx(db_session, paper.id)
        )
        first = len([r for r in seen if r.url.host == S2_HOST])
        seen.clear()
        await ResolveStep(clients={SourceName.S2: s2}, settings=settings).run(
            make_ctx(db_session, paper.id)
        )
        second = len([r for r in seen if r.url.host == S2_HOST])
    assert first == 1
    assert second == 0, "second resolve run must be served from the per-identifier cache"
    citations = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(citations) == 2, f"resolve re-run duplicated citations: {len(citations)}"
    await h.aclose()
