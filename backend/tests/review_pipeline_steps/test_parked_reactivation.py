"""Review tests (T7): explore must not re-enqueue a PARKED ``needs_pdf`` paper.

design §5 / §6.7: a paper that ends in ``needs_pdf`` leaves the queue as ``parked``, "is not
retried automatically, and it re-enters only via ``resume_after_pdf``". The T6 ``PgEnqueuer``
reactivates a parked item on conflict (``state = 'queued'``) — that is what ``resume_after_pdf``
relies on — so if ``explore`` enqueues a cited paper that is parked, the parked item is silently
reactivated: it resumes at ``parse`` (``last_completed_step = pdf_search``), runs the no-op
steps, and the runner's ``_complete`` flips the paper to ``ready`` with the item ``done`` — a
paywalled paper without a PDF becomes ``ready``, and the run counts move it from ``needs_pdf``
to ``ready``.

Expected: these tests FAIL against the current implementation (explore enqueues every resolved
citation, including parked ``needs_pdf`` ones).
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

from paperz.contracts.domain import (
    ExplorationRunState,
    PaperStatus,
    PdfStatus,
    QueueItemKind,
    QueueItemState,
    SettingKey,
    SourceName,
)
from paperz.contracts.fakes import (
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
    RecordingPublisher,
)
from paperz.contracts.pipeline import Priority, StepContext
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
from paperz.pipeline.max_depth import DEFAULT_EXPLORATION_MAX_DEPTH
from paperz.pipeline.run_counts import compute_run_counts
from paperz.pipeline.steps import build_steps
from paperz.pipeline.steps.explore import ExploreStep
from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
from paperz.queue.enqueue import PgEnqueuer

pytestmark = pytest.mark.db

PDF_BYTES = b"%PDF-1.4\n" + b"% review test pdf body\n" * 1024

PREFIX = "10.5555/rv7-"
SEED_DOI = f"{PREFIX}seed"
PW_DOI = f"{PREFIX}pw"
A_DOI = f"{PREFIX}a"
B_DOI = f"{PREFIX}b"

NO_BACKOFF = DispatcherConfig(
    poll_interval_s=0.02,
    heartbeat_interval_s=3600.0,
    stale_heartbeat_s=30.0,
    recover_interval_s=3600.0,
)


def _s2() -> FakeSourceClient:
    """Seed cites [paywalled P, A]; A cites B; B cites P again (the re-citer that runs after
    P has parked, because B sits at depth 2 / lower priority)."""
    papers = [
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi=SEED_DOI),
            title="RV7 seed",
            authors=[SourceAuthor(name="RV7 Seed Author")],
            year=2024,
            references=[
                SourceRef(
                    ids=ExternalIds(doi=PW_DOI),
                    title="RV7 paywalled",
                    year=2020,
                    authors=["RV7 Pw Author"],
                ),
                SourceRef(
                    ids=ExternalIds(doi=A_DOI),
                    title="RV7 a",
                    year=2021,
                    authors=["RV7 A Author"],
                ),
            ],
        ),
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi=PW_DOI),
            title="RV7 paywalled",
            authors=[SourceAuthor(name="RV7 Pw Author")],
            year=2020,
            references=[],
        ),
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi=A_DOI),
            title="RV7 a",
            authors=[SourceAuthor(name="RV7 A Author")],
            year=2021,
            references=[
                SourceRef(
                    ids=ExternalIds(doi=B_DOI),
                    title="RV7 b",
                    year=2022,
                    authors=["RV7 B Author"],
                )
            ],
        ),
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi=B_DOI),
            title="RV7 b",
            authors=[SourceAuthor(name="RV7 B Author")],
            year=2022,
            references=[
                SourceRef(
                    ids=ExternalIds(doi=PW_DOI),
                    title="RV7 paywalled",
                    year=2020,
                    authors=["RV7 Pw Author"],
                )
            ],
        ),
    ]
    return FakeSourceClient(SourceName.S2, papers)


def _provider() -> FakePdfCandidateProvider:
    candidates = {
        str(Identifier(kind=IdKind.DOI, value=doi)): [
            PdfCandidate(url=f"https://pdf.example/{doi}.pdf", source=SourceName.S2)
        ]
        for doi in (SEED_DOI, A_DOI, B_DOI)
    }
    # PW_DOI deliberately absent: no OA copy -> parks as needs_pdf.
    return FakePdfCandidateProvider(candidates)


async def _unit_ctx(
    session: AsyncSession, paper_id: uuid.UUID, run_id: uuid.UUID | None = None
) -> StepContext:
    return StepContext(
        paper_id=paper_id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        depth=0,
        exploration_run_id=run_id,
        session=session,
        enqueue=PgEnqueuer(session, RecordingPublisher()),
        publish=RecordingPublisher(),
    )


async def test_explore_does_not_reactivate_a_parked_needs_pdf_item(
    db_session: AsyncSession,
) -> None:
    """Unit level, with the REAL PgEnqueuer: a cited paper whose item is parked (needs_pdf)
    must stay parked — explore may lower min_depth but must not unpark it."""
    seed = Paper(title="rv7 seed", doi=SEED_DOI, min_depth=0, status=PaperStatus.EXPLORING)
    paywalled = Paper(
        title="rv7 paywalled",
        doi=PW_DOI,
        min_depth=1,
        status=PaperStatus.NEEDS_PDF,
        pdf_status=PdfStatus.NOT_FOUND,
    )
    db_session.add_all([seed, paywalled])
    await db_session.flush()
    db_session.add(Citation(citing_id=seed.id, cited_id=paywalled.id, sources=["s2"]))
    db_session.add(
        QueueItem(
            paper_id=paywalled.id,
            kind=QueueItemKind.PROCESS,
            priority=40,
            depth=1,
            state=QueueItemState.PARKED,
        )
    )
    await db_session.flush()

    result = await ExploreStep().run(await _unit_ctx(db_session, seed.id))

    assert result.outcome == "continue"
    await db_session.flush()
    item = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paywalled.id)))
        .scalars()
        .all()
    )
    assert len(item) == 1
    assert item[0].state == QueueItemState.PARKED, (
        f"explore reactivated the parked needs_pdf item to {item[0].state}"
    )
    paper = (await db_session.execute(select(Paper).where(Paper.id == paywalled.id))).scalar_one()
    assert paper.status == PaperStatus.NEEDS_PDF


@pytest.fixture
async def committed_sm(settings: Settings) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sm = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield sm
    finally:
        async with sm() as session, session.begin():
            paper_ids = (
                (await session.execute(select(Paper.id).where(Paper.doi.like(f"{PREFIX}%"))))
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
                await session.execute(delete(Author).where(Author.name.like("RV7 %")))
            # restore the seeded max depth (this test raises it to 3; the seeded default is 1
            # since C1, migration 0006)
            await session.execute(
                update(Setting)
                .where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH)
                .values(value=DEFAULT_EXPLORATION_MAX_DEPTH)
            )
        await engine.dispose()


async def test_parked_paywalled_paper_stays_needs_pdf_when_cited_again(
    committed_sm: async_sessionmaker[AsyncSession], settings: Settings
) -> None:
    """Integration level, with the REAL dispatcher/runner/enqueuer on committed data.

    Seed -> [P (paywalled), A]; A -> B; B -> P. With max_depth=3, B (depth 2) expands and
    re-cites P *after* P has parked. P must stay ``needs_pdf`` with a ``parked`` item; the run's
    ``needs_pdf`` count must stay 1.
    """
    async with committed_sm() as session, session.begin():
        await session.execute(
            update(Setting).where(Setting.key == SettingKey.EXPLORATION_MAX_DEPTH).values(value=3)
        )
        seed = Paper(
            title="RV7 seed",
            doi=SEED_DOI,
            status=PaperStatus.QUEUED,
            is_seed=True,
            min_depth=0,
        )
        session.add(seed)
        await session.flush()
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=3, state=ExplorationRunState.ACTIVE)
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
        run_id = run.id

    steps = build_steps(
        settings=settings,
        clients={SourceName.S2: _s2()},
        pdf_candidates=_provider(),
        blob_store=InMemoryBlobStore(),
    )
    dispatcher = Dispatcher(committed_sm, Pipeline(steps), NO_BACKOFF)
    with respx.mock(assert_all_called=False) as router:
        router.route().mock(
            return_value=httpx.Response(
                200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
            )
        )
        while await dispatcher.run_once():
            pass

    async with committed_sm() as session:
        paywalled = (
            (await session.execute(select(Paper).where(Paper.doi == PW_DOI))).scalars().all()
        )
        assert len(paywalled) == 1
        pw = paywalled[0]
        items = (
            (await session.execute(select(QueueItem).where(QueueItem.paper_id == pw.id)))
            .scalars()
            .all()
        )
        by_state = Counter(i.state for i in items)
        assert pw.status == PaperStatus.NEEDS_PDF, (
            f"paywalled paper became {pw.status} after being re-cited (design §5: needs_pdf "
            "papers re-enter only via a PDF upload)"
        )
        assert by_state == {QueueItemState.PARKED: 1}, (
            f"parked item was reactivated/re-run: {by_state}"
        )
        counts = await compute_run_counts(session, run_id)
        assert counts["needs_pdf"] == 1, f"run counts lost the needs_pdf paper: {counts}"
        assert counts["ready"] == 3, counts  # seed, A, B — not P
        all_items = (
            (await session.execute(select(QueueItem).where(QueueItem.exploration_run_id == run_id)))
            .scalars()
            .all()
        )
        assert all(i.state.is_terminal for i in all_items)
        assert max(i.depth for i in all_items) <= 3
