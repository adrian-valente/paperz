"""Integration test for the T7 pipeline steps with the REAL queue machinery (T6).

Runs the actual :class:`~paperz.queue.dispatcher.Dispatcher` and
:class:`~paperz.pipeline.base.Pipeline`
against **committed** data (own engine, real commits) with the steps built by
:func:`~paperz.pipeline.steps.build_steps` around fake source clients: a seed with 45
references, one of them paywalled (no OA PDF). PDF downloads are mocked with respx; the blob
store is in-memory. No live network.

Verified (the sprint-1 acceptance for exploration, design §6.6):

- the seed produces 45 depth-1 queue items and 2 depth-2 items, and **no depth-3** item;
- the paywalled reference is parked as ``needs_pdf`` and is **not** expanded (no queue items
  for papers discovered from it);
- the exploration run's counts are kept up to date and the run is not ``done`` while a parked
  item is open;
- re-adding an explored paper as a seed (depth 0) re-runs it and triggers its expansion
  (its references are re-enqueued at depth 1 with ``start_step=explore``, and *their*
  references at depth 2 — still nothing deeper), and resolve stays idempotent (no duplicate
  citations).

All committed rows (papers, stubs, citations, queue items, step timings, runs, authors) are
deleted again after the test.
"""

import uuid
from collections import Counter
from collections.abc import AsyncIterator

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
    QueueItemState,
    SettingKey,
    SourceName,
)
from paperz.contracts.fakes import FakePdfCandidateProvider, FakeSourceClient, InMemoryBlobStore
from paperz.contracts.pipeline import Priority, StepName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    SourceAuthor,
    SourcePaper,
    SourceRef,
)
from paperz.core.settings import Settings
from paperz.models.ops import Setting
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAlias, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.pipeline.base import Pipeline
from paperz.pipeline.run_counts import compute_run_counts
from paperz.pipeline.steps import build_steps
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer

pytestmark = pytest.mark.db

# 25 KB of plausible PDF bytes: above the 10 KB minimum.
PDF_BYTES = b"%PDF-1.4\n" + b"% fake but valid-looking pdf body for tests\n" * 1024

SEED_DOI = "10.5555/t7it-seed"
SEED_ARXIV = "2401.99999"
N_REFS = 45
PAYWALLED_INDEX = N_REFS - 1  # the last reference has no OA PDF
D2_DOIS = ("10.5555/t7it-d2a", "10.5555/t7it-d2b")
DOI_PREFIX = "10.5555/t7it-"

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


def ref_doi(i: int) -> str:
    return f"{DOI_PREFIX}ref{i}"


def s2_id(n: int) -> str:
    return f"{n:040x}"


def make_fake_sources() -> FakeSourceClient:
    """One fake S2 client serving the seed (45 references) and every reference paper (each
    citing the two shared depth-2 papers; the paywalled one cites two private ones)."""
    d2_refs = [
        SourceRef(
            ids=ExternalIds(doi=doi, s2_id=s2_id(1000 + k)),
            title=f"Depth-two paper {doi}",
            year=2019,
            authors=[f"T7 It D2 Author {k}"],
        )
        for k, doi in enumerate(D2_DOIS)
    ]
    papers: list[SourcePaper] = []
    seed_refs = [
        SourceRef(
            ids=ExternalIds(doi=ref_doi(i), s2_id=s2_id(100 + i)),
            title=f"T7 it reference {i}",
            year=2015 + i % 5,
            authors=[f"T7 It Ref Author {i}"],
            contexts=[f"context {i}"],
            intents=["background"],
            is_influential=(i % 2 == 0),
        )
        for i in range(N_REFS)
    ]
    papers.append(
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi=SEED_DOI, arxiv_id=SEED_ARXIV, s2_id=s2_id(1)),
            title="T7 integration seed",
            authors=[SourceAuthor(name="T7 It Seed Author", s2_author_id="900")],
            year=2024,
            venue="T7 It Venue",
            abstract="Seed abstract",
            landing_url=f"https://doi.org/{SEED_DOI}",
            references=seed_refs,
        )
    )
    for i in range(N_REFS):
        if i == PAYWALLED_INDEX:
            refs = [
                SourceRef(
                    ids=ExternalIds(doi=f"{DOI_PREFIX}pw{i}-{k}"),
                    title=f"T7 it paywalled ref {k}",
                    authors=[f"T7 It Pw Author {k}"],
                    year=2010 + k,
                )
                for k in range(2)
            ]
        else:
            refs = d2_refs
        papers.append(
            SourcePaper(
                source=SourceName.S2,
                ids=ExternalIds(doi=ref_doi(i), s2_id=s2_id(100 + i)),
                title=f"T7 it reference {i}",
                authors=[SourceAuthor(name=f"T7 It Ref Author {i}")],
                year=2015 + i % 5,
                references=refs,
            )
        )
    # The two depth-2 papers each cite one private depth-3-candidate reference; they are never
    # enqueued because depth-2 papers are not expanded.
    for k, doi in enumerate(D2_DOIS):
        papers.append(
            SourcePaper(
                source=SourceName.S2,
                ids=ExternalIds(doi=doi, s2_id=s2_id(1000 + k)),
                title=f"Depth-two paper {doi}",
                authors=[SourceAuthor(name=f"T7 It D2 Author {k}")],
                year=2019,
                references=[
                    SourceRef(
                        ids=ExternalIds(doi=f"{DOI_PREFIX}d3-{k}"),
                        title=f"T7 it depth-3 candidate {k}",
                        authors=[f"T7 It D3 Author {k}"],
                        year=2018,
                    )
                ],
            )
        )
    return FakeSourceClient(SourceName.S2, papers)


def make_pdf_provider() -> FakePdfCandidateProvider:
    """OA PDF candidates for every paper except the paywalled reference."""
    candidates: dict[str, list[PdfCandidate]] = {
        str(Identifier(kind=IdKind.DOI, value=SEED_DOI)): [
            PdfCandidate(url=f"https://pdf.example/{SEED_DOI}.pdf", source=SourceName.S2)
        ]
    }
    for i in range(N_REFS):
        if i == PAYWALLED_INDEX:
            continue
        candidates[str(Identifier(kind=IdKind.DOI, value=ref_doi(i)))] = [
            PdfCandidate(url=f"https://pdf.example/{ref_doi(i)}.pdf", source=SourceName.S2)
        ]
    for doi in D2_DOIS:
        candidates[str(Identifier(kind=IdKind.DOI, value=doi))] = [
            PdfCandidate(url=f"https://pdf.example/{doi}.pdf", source=SourceName.S2)
        ]
    for k in range(2):
        doi = f"{DOI_PREFIX}d3-{k}"
        candidates[str(Identifier(kind=IdKind.DOI, value=doi))] = [
            PdfCandidate(url=f"https://pdf.example/{doi}.pdf", source=SourceName.S2)
        ]
    return FakePdfCandidateProvider(candidates)


@pytest.fixture(autouse=True)
async def _exploration_max_depth_2(
    committed_sm: async_sessionmaker[AsyncSession],
) -> AsyncIterator[None]:
    """This integration test exercises depth-2 exploration, so it sets
    ``exploration.max_depth = 2`` explicitly (the seeded default is 1 since C1, migration 0006)
    and restores the seeded 1 afterwards."""
    async with committed_sm() as session, session.begin():
        await session.execute(
            update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=2)
        )
    try:
        yield
    finally:
        async with committed_sm() as session, session.begin():
            await session.execute(
                update(Setting)
                .where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
                .values(value=1)
            )


@pytest.fixture
async def committed_sm(
    settings: Settings,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A committed sessionmaker (real transactions) plus cleanup of every row the test created."""
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield sm
    finally:
        async with sm() as session, session.begin():
            paper_ids = (
                (await session.execute(select(Paper.id).where(Paper.doi.like(f"{DOI_PREFIX}%"))))
                .scalars()
                .all()
            )
            if paper_ids:
                await session.execute(delete(StepTiming).where(StepTiming.paper_id.in_(paper_ids)))
                await session.execute(delete(QueueItem).where(QueueItem.paper_id.in_(paper_ids)))
                await session.execute(
                    delete(Citation).where(
                        (Citation.citing_id.in_(paper_ids)) | (Citation.cited_id.in_(paper_ids))
                    )
                )
                await session.execute(delete(Artifact).where(Artifact.paper_id.in_(paper_ids)))
                await session.execute(
                    delete(PaperAuthor).where(PaperAuthor.paper_id.in_(paper_ids))
                )
                await session.execute(delete(PaperAlias).where(PaperAlias.paper_id.in_(paper_ids)))
                await session.execute(
                    delete(ExplorationRun).where(ExplorationRun.seed_paper_id.in_(paper_ids))
                )
                await session.execute(delete(Paper).where(Paper.id.in_(paper_ids)))
                await session.execute(delete(Author).where(Author.name.like("T7 It %")))
        await engine.dispose()


async def drain(dispatcher: Dispatcher) -> None:
    """Claim and fully process items until nothing is claimable anymore."""
    while await dispatcher.run_once():
        pass


async def paper_by_doi(sm: async_sessionmaker[AsyncSession], doi: str) -> Paper:
    async with sm() as session:
        return (await session.execute(select(Paper).where(Paper.doi == doi))).scalar_one()


async def items_of_run(sm: async_sessionmaker[AsyncSession], run_id: uuid.UUID) -> list[QueueItem]:
    """Items linked to the run (a parked item is detached from its run on park, so phase-1
    assertions use :func:`items_of_test_papers` instead)."""
    async with sm() as session:
        return list(
            (
                await session.execute(
                    select(QueueItem)
                    .where(QueueItem.exploration_run_id == run_id)
                    .order_by(QueueItem.depth, QueueItem.enqueued_at)
                )
            )
            .scalars()
            .all()
        )


async def items_of_test_papers(sm: async_sessionmaker[AsyncSession]) -> list[QueueItem]:
    """All queue items of the papers this test created (any run)."""
    async with sm() as session:
        return list(
            (
                await session.execute(
                    select(QueueItem)
                    .where(
                        QueueItem.paper_id.in_(
                            select(Paper.id).where(Paper.doi.like(f"{DOI_PREFIX}%"))
                        )
                    )
                    .order_by(QueueItem.depth, QueueItem.enqueued_at)
                )
            )
            .scalars()
            .all()
        )


async def test_pipeline_steps_end_to_end_with_real_dispatcher(
    committed_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    s2 = make_fake_sources()
    provider = make_pdf_provider()
    blob_store: BlobStore = InMemoryBlobStore()
    steps = build_steps(
        settings=settings,
        clients={SourceName.S2: s2},
        pdf_candidates=provider,
        blob_store=blob_store,
    )
    pipeline = Pipeline(steps)
    dispatcher = Dispatcher(committed_sm, pipeline, NO_BACKOFF)

    # Seed: paper + exploration run + queue item, committed (as T8b would create them).
    async with committed_sm() as session, session.begin():
        seed = Paper(
            title="T7 integration seed (pre-upsert)",
            doi=SEED_DOI,
            arxiv_id=SEED_ARXIV,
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
        seed_id, run_id = seed.id, run.id

    with respx.mock(assert_all_called=False) as router:
        # Every PDF download serves valid PDF bytes; source clients are fakes (no HTTP).
        router.route().mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        await drain(dispatcher)

    # --- depth-1 and depth-2 items, no depth-3 -------------------------------------
    # (the paywalled paper's parked item is detached from the run, so count by paper)
    items = await items_of_test_papers(committed_sm)
    by_depth = Counter(item.depth for item in items)
    assert by_depth == {0: 1, 1: N_REFS, 2: len(D2_DOIS)}
    assert max(by_depth) == 2
    assert all(item.state in (QueueItemState.DONE, QueueItemState.PARKED) for item in items)

    seed = await paper_by_doi(committed_sm, SEED_DOI)
    assert seed.status == PaperStatus.READY
    assert seed.pdf_status == PdfStatus.FOUND
    assert seed.last_completed_step == StepName.EXPLORE

    # The seed's 45 references became stub papers with citations edges and depth-1 items.
    async with committed_sm() as session:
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
        assert len(citations) == N_REFS
        assert all(c.sources == [SourceName.S2.value] for c in citations)
        stubs = (
            (await session.execute(select(Paper).where(Paper.doi.like(f"{DOI_PREFIX}ref%"))))
            .scalars()
            .all()
        )
        assert len(stubs) == N_REFS
        assert all(s.discovered_from == seed_id for s in stubs)
        assert all(s.min_depth == 1 for s in stubs)
        d2_papers = (
            (await session.execute(select(Paper).where(Paper.doi.in_(D2_DOIS)))).scalars().all()
        )
        assert all(p.min_depth == 2 and p.status == PaperStatus.READY for p in d2_papers)

    # --- the paywalled reference is parked and not expanded --------------------------
    paywalled = await paper_by_doi(committed_sm, ref_doi(PAYWALLED_INDEX))
    assert paywalled.status == PaperStatus.NEEDS_PDF
    assert paywalled.pdf_status == PdfStatus.NOT_FOUND
    async with committed_sm() as session:
        parked = (
            (await session.execute(select(QueueItem).where(QueueItem.paper_id == paywalled.id)))
            .scalars()
            .all()
        )
        assert len(parked) == 1 and parked[0].state == QueueItemState.PARKED
        # Its own references became stubs, but no queue item exists for them (never expanded).
        pw_stubs = (
            (await session.execute(select(Paper).where(Paper.discovered_from == paywalled.id)))
            .scalars()
            .all()
        )
        assert len(pw_stubs) == 2
        stub_items = (
            (
                await session.execute(
                    select(QueueItem).where(QueueItem.paper_id.in_([p.id for p in pw_stubs]))
                )
            )
            .scalars()
            .all()
        )
        assert stub_items == []
        # Depth-3 candidates of the depth-2 papers were never enqueued either.
        d3 = (
            (await session.execute(select(Paper).where(Paper.doi.like(f"{DOI_PREFIX}d3-%"))))
            .scalars()
            .all()
        )
        assert len(d3) == 2
        d3_items = (
            (
                await session.execute(
                    select(QueueItem).where(QueueItem.paper_id.in_([p.id for p in d3]))
                )
            )
            .scalars()
            .all()
        )
        assert d3_items == []

    # --- run counts ------------------------------------------------------------------
    async with committed_sm() as session:
        run_row = (
            await session.execute(select(ExplorationRun).where(ExplorationRun.id == run_id))
        ).scalar_one()
        # Stored incrementally by the steps (last refresh ran mid-pipeline): discovered counts
        # the seed, its 45 references, the 2 depth-2 papers, and the 4 stubs discovered from
        # the depth-2 papers / the parked paywalled paper (never enqueued).
        n_stubs = 2 + 2
        assert run_row.counts["discovered"] == 1 + N_REFS + len(D2_DOIS) + n_stubs
        assert run_row.counts["needs_pdf"] == 1
        # ... and recomputing them now gives the exact partition of the run's papers.
        assert await compute_run_counts(session, run_id) == {
            "discovered": 1 + N_REFS + len(D2_DOIS) + n_stubs,
            # The never-enqueued stubs of the parked paywalled paper (min_depth 2 <= max_depth
            # 2: they may still be enqueued after a PDF upload) stay ``queued`` ...
            "queued": 2,
            "ready": N_REFS + len(D2_DOIS),  # everything except the paywalled one
            "needs_pdf": 1,
            "failed": 0,
            # ... while the depth-3 candidates of the depth-2 papers are beyond the max depth:
            # no item is ever created for them, so C1 counts them as ``unexplored``.
            "unexplored": 2,
        }
        # The last refresh ran while the last item was still running, and the parked item is
        # detached from the run, so the stored state is still active until the next refresh
        # (T8b recomputes on listing runs).
        assert run_row.state == ExplorationRunState.ACTIVE

    # --- re-adding an explored paper as a seed triggers its expansion ----------------
    readded = await paper_by_doi(committed_sm, ref_doi(0))
    assert readded.status == PaperStatus.READY and readded.min_depth == 1
    async with committed_sm() as session, session.begin():
        citations_before = (
            (await session.execute(select(Citation).where(Citation.citing_id == readded.id)))
            .scalars()
            .all()
        )
        assert len(citations_before) == len(D2_DOIS)
        # Re-add as a seed at depth 0 (what T8b does on a repeated paste).
        await session.execute(
            update(Paper).where(Paper.id == readded.id).values(is_seed=True, min_depth=0)
        )
        run2 = ExplorationRun(
            seed_paper_id=readded.id, max_depth=2, state=ExplorationRunState.ACTIVE
        )
        session.add(run2)
        await session.flush()
        await PgEnqueuer(session)(
            paper_id=readded.id,
            kind=QueueItemKind.PROCESS,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run2.id,
            enqueued_by=None,
        )
        run2_id = run2.id

    with respx.mock(assert_all_called=False) as router:
        router.route().mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        await drain(dispatcher)

    items2 = await items_of_run(committed_sm, run2_id)
    by_depth2 = Counter(item.depth for item in items2)
    assert by_depth2[0] == 1  # the re-added seed itself
    # Its two cited papers were re-enqueued at depth 1, starting at explore only ...
    d2_items = [i for i in items2 if i.depth == 1]
    assert len(d2_items) == len(D2_DOIS)
    assert all(i.start_step == StepName.EXPLORE for i in d2_items)
    assert all(i.state == QueueItemState.DONE for i in items2)
    # ... and their own references were enqueued at depth 2 (the expansion happened) ...
    assert by_depth2[2] == 2
    # ... but never deeper.
    assert max(by_depth2) == 2
    async with committed_sm() as session:
        citations_after = (
            (await session.execute(select(Citation).where(Citation.citing_id == readded.id)))
            .scalars()
            .all()
        )
        assert len(citations_after) == len(citations_before)  # resolve stayed idempotent
        d2_papers = (
            (await session.execute(select(Paper).where(Paper.doi.in_(D2_DOIS)))).scalars().all()
        )
        assert all(p.min_depth == 1 for p in d2_papers)  # lowered by the shorter path
