"""Request-count regression tests for batch Semantic Scholar calls per exploration level).

Runs the **real** pipeline (dispatcher + steps built by ``build_steps``) with the **real**
:class:`~paperz.sources.semantic_scholar.SemanticScholarClient` (per-identifier cache over the
in-memory ``CacheRepo``) and the real
:class:`~paperz.sources.pdf_candidates.SourcePdfCandidateProvider`, against respx. The S2
responses are *derived* from the synthetic fixtures in ``tests/fixtures/s2/`` (no live network,
no key; the real recordings live in ``tests/fixtures_private/s2/``):

- the seed is BERT (``arXiv:1810.04805``), whose paper object is derived from the synthetic
 ``GET /paper/arXiv:1810.04805/references`` fixture's ``citingPaperInfo`` (plus derived
 ``paperId``/``externalIds``/venue/abstract) and whose 63 references are the synthetic
 ``data[].citedPaper`` objects, embedded in the batch response exactly as S2 does when
 ``references.*`` fields are requested;
- each reference answers batch lookups with a derived paper object (its own fixture metadata,
 a derived ``openAccessPdf`` and, for the depth-2 scenario, one derived reference of its own).

Counting requests per host with respx, the mandatory assertions are:

- adding the seed and running the real pipeline at **max depth 1** makes **2 S2 requests in
 total** (seed batch + one prefetch batch for all cited papers), both ``POST /paper/batch``;
- the **depth-2** scenario makes a bounded number of S2 requests — one batch per exploration
 level plus one per expanding paper, i.e. proportional to ``ceil(papers/chunk)`` — and again
 only ``POST /paper/batch``;
- in both scenarios **zero** ``GET /paper/{id}`` (the PDF-candidate path's old redundant call)
 and **zero** ``GET /paper/{id}/references`` are made.
"""

import hashlib
import json
import uuid
from collections import Counter
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from paperz.contracts.blobstore import BlobStore
from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    SettingKey,
    SourceName,
)
from paperz.contracts.fakes import InMemoryBlobStore
from paperz.contracts.pipeline import Priority
from paperz.core.settings import Settings
from paperz.models.ops import Setting
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAlias, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.pipeline.base import Pipeline
from paperz.pipeline.pdf_fetch import ArxivGate
from paperz.pipeline.steps import build_steps
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer
from paperz.sources.pdf_candidates import SourcePdfCandidateProvider
from paperz.sources.semantic_scholar import DEFAULT_BATCH_SIZE, SemanticScholarClient
from tests.fixture_support import FIXTURES_DIR, Harness

pytestmark = pytest.mark.db

# 25 KB of plausible PDF bytes: above the 10 KB minimum.
PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024

S2_HOST = "api.semanticscholar.org"
S2_BATCH_PATH = "/graph/v1/paper/batch"

BERT_ARXIV = "1810.04805"
# BERT's DOI, as carried by the openAccessPdf URL of the BERT references fixture.
BERT_DOI = "10.18653/v1/n19-1423"
BERT_S2_ID = hashlib.sha256(f"arXiv:{BERT_ARXIV}".encode()).hexdigest()[:40]

#: Derived depth-2 references: one per depth-1 child (deterministic).
D2_REFS_PER_CHILD = 1

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


# --- derived S2 batch data (from the synthetic fixtures; marked derived) ----------------


def _bert_references_envelope() -> dict[str, Any]:
    matches = sorted(FIXTURES_DIR.glob("s2/*arXiv_1810_04805_references*.json"))
    assert len(matches) == 1, "synthetic BERT references fixture not found"
    envelope: dict[str, Any] = json.loads(matches[0].read_text())
    return envelope


DERIVED_NOTE = (
    "derived from the synthetic s2/GET_..._arXiv_1810_04805_references_... fixture "
    "(citingPaperInfo + data[].citedPaper); not recorded live"
)


def build_bert_object() -> dict[str, Any]:
    """The BERT paper object for batch responses: citingPaperInfo of the synthetic references
    fixture plus derived paperId/externalIds/venue/abstract/date (marked derived)."""
    envelope = _bert_references_envelope()
    body: dict[str, Any] = json.loads(envelope["response"]["body"])
    citing: dict[str, Any] = body["citingPaperInfo"]
    bert: dict[str, Any] = {
        "paperId": BERT_S2_ID,
        "externalIds": {"ArXiv": BERT_ARXIV, "DOI": BERT_DOI},
        "title": citing["title"],
        "authors": citing["authors"],
        "year": 2019,
        "venue": "NAACL-HLT 2019",
        "abstract": f"Derived abstract ({DERIVED_NOTE}).",
        "url": f"https://www.semanticscholar.org/paper/{BERT_S2_ID}",
        "publicationDate": "2019-06-02",
        "referenceCount": len(body["data"]),
        "openAccessPdf": citing["openAccessPdf"],
        "references": [item["citedPaper"] for item in body["data"]],
    }
    return bert


def _d2_ref(parent_paper_id: str, index: int) -> dict[str, Any]:
    seed = f"{parent_paper_id}#d2-{index}"
    digest = hashlib.sha256(seed.encode()).hexdigest()
    # Distinct title/author/year per derived paper, so T4b's fuzzy dedup never merges two of them.
    return {
        "paperId": digest[:40],
        "externalIds": {"DOI": f"10.5555/b1-{digest[:12]}"},
        "title": f"Derived depth-2 study {digest} ({DERIVED_NOTE})",
        "authors": [{"name": f"Derived Author {digest[:6]}"}],
        "year": 2010 + int(digest[:4], 16) % 15,
    }


def _child_paper_id(cited: dict[str, Any]) -> str:
    """The child's S2 paper id: the fixture's one, or derived from its DOI when it has none."""
    recorded = cited.get("paperId")
    if isinstance(recorded, str) and recorded:
        return recorded
    ext = cited.get("externalIds") or {}
    doi = ext.get("DOI")
    seed = f"doi:{doi}" if isinstance(doi, str) else json.dumps(ext, sort_keys=True)
    return hashlib.sha256(seed.encode()).hexdigest()[:40]


def _child_ids(cited: dict[str, Any]) -> list[str]:
    """The S2 paper ids (``DOI:...`` etc.) a reference answers to, or ``[]`` when the
    reference carries no id the client understands (it then stays a raw citation)."""
    ext = cited.get("externalIds") or {}
    ids: list[str] = []
    paper_id = _child_paper_id(cited)
    if isinstance(cited.get("paperId"), str) and cited["paperId"]:
        ids.append(paper_id)
    if isinstance(ext.get("DOI"), str):
        ids.append(f"DOI:{ext['DOI'].lower()}")
    if isinstance(ext.get("ArXiv"), str):
        ids.append(f"arXiv:{ext['ArXiv']}")
    if isinstance(ext.get("PubMed"), str):
        ids.append(f"PMID:{ext['PubMed']}")
    return ids


def build_papers_by_id() -> dict[str, dict[str, Any]]:
    """Map every S2 paper id (``DOI:...``, ``arXiv:...``, bare S2 id) to its derived batch entry."""
    bert = build_bert_object()
    papers_by_id: dict[str, dict[str, Any]] = {
        f"arXiv:{BERT_ARXIV}": bert,
        f"DOI:{BERT_DOI}": bert,
        BERT_S2_ID: bert,
    }
    for cited in bert["references"]:
        if not _child_ids(cited):
            continue  # no usable id: stays a raw_reference citation, never looked up
        child = dict(cited)
        child["paperId"] = _child_paper_id(cited)
        child["openAccessPdf"] = {
            "url": f"https://oa.example.com/pdf/{child['paperId']}.pdf",
            "status": "GREEN",
            "license": "cc-by",
        }
        child["references"] = [_d2_ref(child["paperId"], i) for i in range(D2_REFS_PER_CHILD)]
        for key in _child_ids(cited):
            papers_by_id[key] = child
        # The derived depth-2 references answer their own prefetch with a full record.
        for ref in child["references"]:
            d2 = dict(ref)
            d2["openAccessPdf"] = {
                "url": f"https://oa.example.com/pdf/{ref['paperId']}.pdf",
                "status": "GREEN",
                "license": "cc-by",
            }
            d2["references"] = []
            papers_by_id[ref["paperId"]] = d2
            doi = (ref.get("externalIds") or {}).get("DOI")
            if isinstance(doi, str):
                papers_by_id[f"DOI:{doi.lower()}"] = d2
    return papers_by_id


def n_children() -> int:
    """How many of BERT's 63 synthetic references carry a usable id (the rest stay raw)."""
    return sum(1 for cited in build_bert_object()["references"] if _child_ids(cited))


def make_respx_handler(
    papers_by_id: dict[str, dict[str, Any]], s2_requests: list[tuple[str, str]]
) -> Any:
    """Catch-all respx handler: S2 batch per requested id, PDF bytes for PDF-shaped URLs,
    404 for anything else (so unexpected requests are visible)."""

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        path = request.url.path
        if host == S2_HOST:
            s2_requests.append((request.method, path))
            if request.method == "POST" and path == S2_BATCH_PATH:
                body = json.loads(request.content)
                return httpx.Response(
                    200, json=[papers_by_id.get(i) for i in body["ids"]], request=request
                )
            return httpx.Response(
                404, json={"error": f"unexpected S2 request {path}"}, request=request
            )
        if path.endswith(".pdf") or "/pdf/" in path:
            return httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}, request=request
            )
        return httpx.Response(404, json={"error": f"unexpected {host}{path}"}, request=request)

    return handler


# --- fixtures ---------------------------------------------------------------------------


@pytest.fixture
async def committed_sm(settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A committed sessionmaker (real transactions) plus cleanup of every row the test created."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    async with sm() as session:
        paper_ids = (await session.execute(select(Paper.id))).scalars().all()
        author_ids = (await session.execute(select(Author.id))).scalars().all()
    try:
        yield sm
    finally:
        async with sm() as session, session.begin():
            new_papers = (
                (await session.execute(select(Paper.id).where(Paper.id.not_in(paper_ids))))
                .scalars()
                .all()
            )
            if new_papers:
                await session.execute(delete(StepTiming).where(StepTiming.paper_id.in_(new_papers)))
                await session.execute(delete(QueueItem).where(QueueItem.paper_id.in_(new_papers)))
                await session.execute(
                    delete(Citation).where(
                        (Citation.citing_id.in_(new_papers)) | (Citation.cited_id.in_(new_papers))
                    )
                )
                await session.execute(delete(Artifact).where(Artifact.paper_id.in_(new_papers)))
                await session.execute(
                    delete(PaperAuthor).where(PaperAuthor.paper_id.in_(new_papers))
                )
                await session.execute(delete(PaperAlias).where(PaperAlias.paper_id.in_(new_papers)))
                await session.execute(
                    delete(ExplorationRun).where(ExplorationRun.seed_paper_id.in_(new_papers))
                )
                await session.execute(delete(Paper).where(Paper.id.in_(new_papers)))
                new_authors = (
                    (await session.execute(select(Author.id).where(Author.id.not_in(author_ids))))
                    .scalars()
                    .all()
                )
                if new_authors:
                    await session.execute(
                        delete(PaperAuthor).where(PaperAuthor.author_id.in_(new_authors))
                    )
                    await session.execute(delete(Author).where(Author.id.in_(new_authors)))
        await engine.dispose()


@pytest.fixture(autouse=True)
async def _restore_max_depth(committed_sm: async_sessionmaker[AsyncSession]) -> AsyncIterator[None]:
    """The max-depth setting is committed state: always restore the seeded default of 1 (C1,
    migration 0006)."""
    yield
    await _set_max_depth(committed_sm, 1)


async def drain(dispatcher: Dispatcher) -> None:
    while await dispatcher.run_once():
        pass


async def _set_max_depth(sm: async_sessionmaker[AsyncSession], depth: int) -> None:
    async with sm() as session, session.begin():
        await session.execute(
            update(Setting)
            .where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
            .values(value=depth)
        )


async def _seed_paper(sm: async_sessionmaker[AsyncSession]) -> uuid.UUID:
    async with sm() as session, session.begin():
        seed = Paper(
            title="BERT (pre-upsert)",
            arxiv_id=BERT_ARXIV,
            status=PaperStatus.QUEUED,
            is_seed=True,
            min_depth=0,
        )
        session.add(seed)
        await session.flush()
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state=ExplorationRunState.ACTIVE)
        session.add(run)
        await session.flush()
        await PgEnqueuer(session)(
            paper_id=seed.id,
            kind=QueueItemKind.PROCESS,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run.id,
            enqueued_by=None,
        )
        return seed.id


async def _run_pipeline(
    committed_sm: async_sessionmaker[AsyncSession],
    settings: Settings,
    harness: Harness,
    s2_requests: list[tuple[str, str]],
) -> uuid.UUID:
    """Seed BERT and drain the real pipeline with the real S2 client + PDF provider."""
    import paperz.pipeline.pdf_fetch as pdf_fetch_module

    s2 = SemanticScholarClient(harness.source_http(SourceName.S2), cache=harness.cache)
    provider = SourcePdfCandidateProvider(s2=s2)
    blob_store: BlobStore = InMemoryBlobStore()
    steps = build_steps(
        settings=settings,
        clients={SourceName.S2: s2},
        pdf_candidates=provider,
        blob_store=blob_store,
    )
    dispatcher = Dispatcher(committed_sm, Pipeline(steps), NO_BACKOFF)
    handler = make_respx_handler(build_papers_by_id(), s2_requests)
    # The arXiv politeness gate would really sleep 3 s per arXiv PDF; the test serves PDFs
    # instantly through respx, so a zero-interval gate is swapped in for the duration.
    original_gate = pdf_fetch_module._DEFAULT_ARXIV_GATE
    pdf_fetch_module._DEFAULT_ARXIV_GATE = ArxivGate(min_interval_s=0.0)
    try:
        with respx.mock(assert_all_called=False) as router:
            router.route().mock(side_effect=handler)
            seed_id = await _seed_paper(committed_sm)
            await drain(dispatcher)
    finally:
        pdf_fetch_module._DEFAULT_ARXIV_GATE = original_gate
    return seed_id


async def _items_by_depth(
    sm: async_sessionmaker[AsyncSession], before_ids: list[uuid.UUID]
) -> Counter[int]:
    async with sm() as session:
        rows = (
            (
                await session.execute(
                    select(QueueItem.depth).where(
                        QueueItem.paper_id.in_(select(Paper.id).where(Paper.id.not_in(before_ids)))
                    )
                )
            )
            .scalars()
            .all()
        )
    return Counter(rows)


async def _paper_ids_before(sm: async_sessionmaker[AsyncSession]) -> list[uuid.UUID]:
    async with sm() as session:
        return list((await session.execute(select(Paper.id))).scalars().all())


def _assert_only_batch_requests(s2_requests: list[tuple[str, str]]) -> None:
    """No ``GET /paper/{id}`` (the PDF-candidate path's old redundant call) and no
    ``GET /paper/{id}/references``: everything went through ``POST /paper/batch``."""
    assert s2_requests, "expected at least one S2 request"
    for method, path in s2_requests:
        assert (method, path) == ("POST", S2_BATCH_PATH), f"unexpected S2 request {method} {path}"


# --- the tests --------------------------------------------------------------------------


async def test_depth_1_seed_with_63_references_costs_at_most_3_s2_requests(
    committed_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    before_ids = await _paper_ids_before(committed_sm)
    await _set_max_depth(committed_sm, 1)
    harness = Harness()
    s2_requests: list[tuple[str, str]] = []
    try:
        seed_id = await _run_pipeline(committed_sm, settings, harness, s2_requests)
    finally:
        await harness.aclose()

    _assert_only_batch_requests(s2_requests)
    # seed batch + ONE prefetch batch for all cited papers (their ~140 ids fit the default
    # 500-id chunk) — no per-paper calls, no fallback.
    assert len(s2_requests) == 2, f"S2 requests at depth 1: {s2_requests}"
    print(f"\nDEPTH-1 S2 REQUESTS: {len(s2_requests)} -> {s2_requests}")

    async with committed_sm() as session:
        seed = (await session.execute(select(Paper).where(Paper.id == seed_id))).scalar_one()
        assert seed.status == PaperStatus.READY
        assert seed.pdf_status == PdfStatus.FOUND
        citations = (
            (
                await session.execute(
                    select(Citation).where(
                        Citation.citing_id == seed_id, Citation.cited_id.is_not(None)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(citations) == n_children()  # every id-bearing reference became a stub
        total = (
            (await session.execute(select(Citation).where(Citation.citing_id == seed_id)))
            .scalars()
            .all()
        )
        # 63 synthetic references: 59 resolved + 4 id-less. Two of the id-less ones are junk
        # (sentence fragments stored as "references") and are filtered by the resolve step
        # (PR "resolve unresolved references"), so 61 citations remain: 59 resolved + 2 raw.
        assert len(total) == 61
    by_depth = await _items_by_depth(committed_sm, before_ids)
    assert by_depth == {0: 1, 1: n_children()}  # no depth-2 items at max depth 1


async def test_depth_2_s2_requests_are_bounded_by_batches_per_level(
    committed_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    await _set_max_depth(committed_sm, 2)  # depth 2 explicitly (the seeded default is 1 since C1)
    before_ids = await _paper_ids_before(committed_sm)
    harness = Harness()
    s2_requests: list[tuple[str, str]] = []
    try:
        seed_id = await _run_pipeline(committed_sm, settings, harness, s2_requests)
    finally:
        await harness.aclose()

    _assert_only_batch_requests(s2_requests)
    bert = build_bert_object()
    n_kids = n_children()
    n_d2 = n_kids * D2_REFS_PER_CHILD
    # 1 seed resolve batch + ceil(child ids / batch_size) prefetch batches at depth 1
    # + one batch per expanding depth-1 paper for its own cited papers (ceil(refs/chunk) each).
    n_child_ids = sum(len(_child_ids(cited)) for cited in bert["references"] if _child_ids(cited))
    expected_bound = (
        1
        + -(-n_child_ids // DEFAULT_BATCH_SIZE)
        + n_kids * -(-D2_REFS_PER_CHILD // DEFAULT_BATCH_SIZE)
    )
    assert len(s2_requests) <= expected_bound, (
        f"depth-2 S2 requests {len(s2_requests)} exceed the bound {expected_bound}: {s2_requests}"
    )
    print(
        f"\nDEPTH-2 S2 REQUESTS: {len(s2_requests)} (bound {expected_bound}; "
        f"{n_kids} depth-1 papers, {n_d2} depth-2 papers)"
    )

    by_depth = await _items_by_depth(committed_sm, before_ids)
    assert by_depth[0] == 1 and by_depth[1] == n_kids and by_depth[2] == n_d2
    assert max(by_depth) == 2  # never deeper
    async with committed_sm() as session:
        seed = (await session.execute(select(Paper).where(Paper.id == seed_id))).scalar_one()
        assert seed.status == PaperStatus.READY
