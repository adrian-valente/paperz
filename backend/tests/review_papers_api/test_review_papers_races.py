"""Race behaviour of the ``POST /papers`` building blocks, and the queue overview's claim filter.

When two requests add the *same* identifier / publisher URL concurrently, the add sequence
(``paper_by_landing_url`` / ``find_existing`` + ``upsert_paper`` + ``PgEnqueuer``) must not create
duplicate papers or open queue items, even without the route's own advisory lock: the tests run
it with two independent sessions and an ``asyncio.Barrier`` that forces both sessions to do
their lookup *before* either inserts — the worst-case interleaving. (The route-level sequence,
lock included, is tested in ``test_api_papers.py``.)

Data is committed (real transactions), so the interleaving is real; created rows are registered
on ``committed_db`` for cleanup.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import delete, func, select, text

from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName, UserRole
from paperz.contracts.pipeline import Priority
from paperz.contracts.sources import ExternalIds, SourcePaper, UnresolvedUrl
from paperz.models.papers import Artifact, Paper
from paperz.models.queue import ExplorationRun, QueueItem
from paperz.models.users import User
from paperz.pipeline.dedup import ID_COLUMNS, find_existing
from paperz.pipeline.identifiers import parse_identifier
from paperz.pipeline.upsert import paper_by_landing_url, upsert_paper
from paperz.queue.enqueue import PgEnqueuer
from tests.test_queue_support import CommittedDB
from tests.test_queue_support import committed_db as committed_db  # fixture re-export

pytestmark = pytest.mark.db

PUBLISHER_URL = "https://www.nature.com/articles/s41586-021-03819-2"
DOI = "10.1234/concurrent.race"

_USERS: list[UUID] = []


async def _committed_user(committed_db: CommittedDB) -> User:
    user = User(
        id=uuid.uuid4(),
        email=f"review-t8b-{uuid.uuid4()}@example.com",
        password_hash="not-a-real-hash",
        name="Review User",
        role=UserRole.MEMBER,
    )
    async with committed_db.sm() as session, session.begin():
        session.add(user)
    _USERS.append(user.id)
    return user


@pytest.fixture(autouse=True)
async def _cleanup_users(committed_db: CommittedDB) -> AsyncIterator[None]:
    yield
    if _USERS:
        async with committed_db.sm() as session, session.begin():
            await session.execute(delete(User).where(User.id.in_(_USERS)))
        _USERS.clear()


def _register(committed_db: CommittedDB, *papers: Paper) -> None:
    for paper in papers:
        if paper.id not in committed_db.paper_ids:
            committed_db.paper_ids.append(paper.id)


async def _add_publisher_url(
    committed_db: CommittedDB, user: User, barrier: asyncio.Barrier
) -> Paper:
    """The ``UnresolvedUrl`` branch of ``POST /papers``, without the route's advisory lock."""
    sm = committed_db.sm
    async with sm() as session, session.begin():
        paper = await paper_by_landing_url(session, PUBLISHER_URL)
        await barrier.wait()  # both requests have now looked up, neither has inserted
        created = False
        if paper is None:
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ExternalIds(), landing_url=PUBLISHER_URL),
                is_seed=True,
                min_depth=0,
                added_by=user.id,
            )
            paper, created = result.paper, result.created
        if not created:
            paper.is_seed = True
            paper.min_depth = 0
            if paper.added_by is None:
                paper.added_by = user.id
        run = ExplorationRun(seed_paper_id=paper.id, max_depth=2)
        session.add(run)
        await session.flush()
        await PgEnqueuer(session)(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run.id,
            enqueued_by=user.id,
        )
        _register(committed_db, paper)
        return paper


async def _add_doi(committed_db: CommittedDB, user: User, barrier: asyncio.Barrier) -> Paper:
    """The known-identifier branch of ``POST /papers``, without the route's advisory lock."""
    sm = committed_db.sm
    parsed = parse_identifier(DOI)
    assert not isinstance(parsed, UnresolvedUrl)
    async with sm() as session, session.begin():
        existing = await find_existing(session, parsed)
        await barrier.wait()  # both requests have now looked up, neither has inserted
        created = False
        if existing is not None:
            paper = existing
        else:
            ids = ExternalIds(**{ID_COLUMNS[parsed.kind]: parsed.value})
            result = await upsert_paper(
                session,
                SourcePaper(source=SourceName.HUMAN, ids=ids),
                is_seed=True,
                min_depth=0,
                added_by=user.id,
            )
            paper, created = result.paper, result.created
        if not created:
            paper.is_seed = True
            paper.min_depth = 0
            if paper.added_by is None:
                paper.added_by = user.id
        run = ExplorationRun(seed_paper_id=paper.id, max_depth=2)
        session.add(run)
        await session.flush()
        await PgEnqueuer(session)(
            paper_id=paper.id,
            kind=QueueItemKind.PROCESS,
            priority=Priority.USER_ADDED,
            depth=0,
            exploration_run_id=run.id,
            enqueued_by=user.id,
        )
        _register(committed_db, paper)
        return paper


async def _paper_ids_by_landing(committed_db: CommittedDB) -> list[UUID]:
    async with committed_db.sm() as session:
        return list(
            (
                await session.execute(
                    select(Paper.id)
                    .join(Artifact, Artifact.paper_id == Paper.id)
                    .where(Artifact.kind == "landing_url", Artifact.url == PUBLISHER_URL)
                )
            )
            .scalars()
            .all()
        )


async def _paper_ids_by_doi(committed_db: CommittedDB) -> list[UUID]:
    async with committed_db.sm() as session:
        return list(
            (await session.execute(select(Paper.id).where(Paper.doi == DOI))).scalars().all()
        )


async def _open_items_and_runs(committed_db: CommittedDB, paper_ids: list[UUID]) -> tuple[int, int]:
    async with committed_db.sm() as session:
        items = (
            await session.execute(
                select(func.count())
                .select_from(QueueItem)
                .where(
                    QueueItem.paper_id.in_(paper_ids),
                    QueueItem.state.in_(["queued", "running", "parked"]),
                )
            )
        ).scalar_one()
        runs = (
            await session.execute(
                select(func.count())
                .select_from(ExplorationRun)
                .where(ExplorationRun.seed_paper_id.in_(paper_ids))
            )
        ).scalar_one()
    return items, runs


async def test_concurrent_same_publisher_url_creates_one_paper(
    committed_db: CommittedDB,
) -> None:
    """Two users paste the same publisher URL at the same time: exactly one placeholder paper
    and one open queue item (the partial unique index allows only one open item per paper)."""
    user = await _committed_user(committed_db)
    barrier = asyncio.Barrier(2)
    papers = await asyncio.gather(
        _add_publisher_url(committed_db, user, barrier),
        _add_publisher_url(committed_db, user, barrier),
    )
    paper_ids = await _paper_ids_by_landing(committed_db)
    items, runs = await _open_items_and_runs(committed_db, paper_ids)
    assert len({p.id for p in papers}) == 1, (
        f"duplicate placeholder papers for one URL: {[p.id for p in papers]}"
    )
    assert len(paper_ids) == 1
    assert items == 1, f"duplicate open queue items: {items}"
    # this sequence creates a run per call (the route reuses the active one); both link to the
    # one paper
    assert runs == 2


async def test_concurrent_same_doi_creates_one_paper_and_one_item(
    committed_db: CommittedDB,
) -> None:
    """Two users paste the same DOI at the same time: ``upsert_paper``'s advisory lock plus the
    enqueuer's ``ON CONFLICT`` must yield one paper and one open queue item."""
    user = await _committed_user(committed_db)
    barrier = asyncio.Barrier(2)
    papers = await asyncio.gather(
        _add_doi(committed_db, user, barrier),
        _add_doi(committed_db, user, barrier),
    )
    paper_ids = await _paper_ids_by_doi(committed_db)
    items, _runs = await _open_items_and_runs(committed_db, paper_ids)
    assert len({p.id for p in papers}) == 1, (
        f"duplicate papers for one DOI: {[p.id for p in papers]}"
    )
    assert len(paper_ids) == 1
    assert items == 1, f"duplicate open queue items: {items}"


async def test_sequential_readd_of_publisher_url_after_commit_dedupes(
    committed_db: CommittedDB,
) -> None:
    """Sanity: after the first add commits, the landing-URL lookup finds the placeholder."""
    user = await _committed_user(committed_db)
    first = await _add_publisher_url(committed_db, user, asyncio.Barrier(1))
    second = await _add_publisher_url(committed_db, user, asyncio.Barrier(1))
    assert second.id == first.id
    paper_ids = await _paper_ids_by_landing(committed_db)
    items, _ = await _open_items_and_runs(committed_db, paper_ids)
    assert len(paper_ids) == 1
    assert items == 1


async def test_queue_overview_next_items_matches_claim_filter(
    committed_db: CommittedDB,
) -> None:
    """``GET /queue``'s ``next_items`` must show exactly what the dispatcher will claim:
    items in retry backoff (``not_before`` in the future) and items of paused runs appear in
    neither ``next_items`` nor as claimable."""
    from paperz.pipeline.base import Pipeline
    from paperz.queue.dispatcher import Dispatcher, DispatcherConfig
    from paperz.queue.fakes import fake_steps
    from paperz.queue.service import _next_items

    sm = committed_db.sm
    async with sm() as session, session.begin():
        # isolate from leftover state (e.g. a killed previous run): cancel all existing items
        await session.execute(
            text(
                "UPDATE queue_items SET state = 'cancelled', finished_at = now() "
                "WHERE state IN ('queued', 'running', 'parked')"
            )
        )
        seed = Paper(title="seed", is_seed=True, status=PaperStatus.READY)
        backoff_p = Paper(title="backoff")
        paused_p = Paper(title="paused-run-item")
        normal_p = Paper(title="normal")
        session.add_all([seed, backoff_p, paused_p, normal_p])
        await session.flush()
        run = ExplorationRun(seed_paper_id=seed.id, max_depth=2, state="paused")
        session.add(run)
        await session.flush()
        session.add(
            QueueItem(
                paper_id=backoff_p.id,
                priority=90,
                not_before=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        session.add(QueueItem(paper_id=paused_p.id, priority=80, exploration_run_id=run.id))
        session.add(QueueItem(paper_id=normal_p.id, priority=10))
        await session.flush()
        _register(committed_db, seed, backoff_p, paused_p, normal_p)

    async with sm() as session:
        items = await _next_items(session, 50)
    titles = [i.paper.title for i in items]
    assert titles == ["normal"], f"next_items should only contain claimable items, got {titles}"
    assert [i.position for i in items] == [1]

    config = DispatcherConfig(
        poll_interval_s=0.05,
        heartbeat_interval_s=3600.0,
        stale_heartbeat_s=30.0,
        recover_interval_s=3600.0,
    )
    dispatcher = Dispatcher(sm, Pipeline(fake_steps()), config)
    claimed = await dispatcher.claim_next()
    assert claimed is not None
    async with sm() as session:
        row = (
            await session.execute(
                select(QueueItem.paper_id, QueueItem.state).where(QueueItem.id == claimed)
            )
        ).one()
        title = (
            await session.execute(select(Paper.title).where(Paper.id == row.paper_id))
        ).scalar_one()
    assert title == "normal"
    assert row.state == "running"
