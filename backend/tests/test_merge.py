"""Tests for ``paperz.pipeline.upsert.merge_papers`` (T4b): repointing every foreign key to
``papers``, citation de-duplication and self-citation removal, the merged open queue item, and
``paper_aliases`` bookkeeping for the dropped paper's external IDs.

The test asserts, via :func:`paper_foreign_keys` introspection, that **no row anywhere in the
schema** still references the dropped paper afterwards.
"""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import (
    ArtifactKind,
    ExplorationRunState,
    PaperStatus,
    QueueItemKind,
    QueueItemState,
    SourceName,
)
from paperz.contracts.pipeline import StepName
from paperz.contracts.sources import IdKind
from paperz.models import Base
from paperz.models.papers import Artifact, Author, Citation, Paper, PaperAlias, PaperAuthor
from paperz.models.queue import ExplorationRun, QueueItem, StepTiming
from paperz.models.users import User, UserPaperState
from paperz.pipeline.upsert import merge_papers, paper_foreign_keys


async def make_user(db_session: AsyncSession, email: str) -> User:
    user = User(email=email, password_hash="x", name=email)
    db_session.add(user)
    await db_session.flush()
    return user


async def make_author(db_session: AsyncSession, name: str) -> Author:
    author = Author(name=name)
    db_session.add(author)
    await db_session.flush()
    return author


@pytest.mark.db
async def test_paper_foreign_keys_covers_expected_tables() -> None:
    fks = paper_foreign_keys()
    assert fks["papers"] == ["discovered_from"]
    assert set(fks["citations"]) == {"citing_id", "cited_id"}
    assert fks["paper_authors"] == ["paper_id"]
    assert fks["artifacts"] == ["paper_id"]
    assert fks["paper_aliases"] == ["paper_id"]
    assert fks["user_paper_state"] == ["paper_id"]
    assert fks["exploration_runs"] == ["seed_paper_id"]
    assert fks["queue_items"] == ["paper_id"]
    assert fks["step_timings"] == ["paper_id"]


@pytest.mark.db
async def test_merge_repoints_everything(db_session: AsyncSession) -> None:
    user = await make_user(db_session, "merge@example.com")
    other = Paper(title="Other paper")
    keep = Paper(
        title="Keep title",
        doi="10.1/keep",
        pmid="111",
        year=2020,
        citation_key="keep2020keep",
        min_depth=2,
        is_seed=False,
        field_sources={"title": SourceName.S2},
        status=PaperStatus.READY,
    )
    drop = Paper(
        title="Drop title",
        abstract="Drop abstract",
        arxiv_id="2101.00001",
        s2_id="a" * 40,
        pmid="222",
        pmcid="PMC1234567",
        year=2021,
        venue="Drop venue",
        min_depth=0,
        is_seed=True,
        field_sources={"abstract": SourceName.CROSSREF, "venue": SourceName.ARXIV},
    )
    db_session.add_all([other, keep, drop])
    await db_session.flush()
    keep.discovered_from = drop.id  # becomes NULL after the merge (no self-reference)
    db_session.add(Paper(title="Discovered from drop", discovered_from=drop.id))
    await db_session.flush()

    author_a = await make_author(db_session, "Alice Smith")
    author_b = await make_author(db_session, "Bob Jones")
    # keep: A@0 ; drop: A@0 (duplicate) and B@1 (moves over)
    db_session.add(PaperAuthor(paper_id=keep.id, author_id=author_a.id, position=0))
    db_session.add(PaperAuthor(paper_id=drop.id, author_id=author_a.id, position=0))
    db_session.add(PaperAuthor(paper_id=drop.id, author_id=author_b.id, position=1))
    # artifacts
    db_session.add(
        Artifact(
            paper_id=drop.id,
            kind=ArtifactKind.PDF,
            storage_key="pdf/ab/cd/x.pdf",
            source=SourceName.UNPAYWALL,
        )
    )
    db_session.add(
        Artifact(paper_id=keep.id, kind=ArtifactKind.LANDING_URL, url="https://keep.example")
    )
    # citations: keep->other, drop->other (duplicate edge), other->drop, other->keep (dup),
    # drop->keep and keep->drop (self-citations after merge), drop raw unresolved ref.
    db_session.add(Citation(citing_id=keep.id, cited_id=other.id, sources=["s2"]))
    db_session.add(Citation(citing_id=drop.id, cited_id=other.id, sources=["crossref"]))
    db_session.add(Citation(citing_id=other.id, cited_id=drop.id, sources=["s2"]))
    db_session.add(Citation(citing_id=other.id, cited_id=keep.id, sources=["arxiv"]))
    db_session.add(Citation(citing_id=drop.id, cited_id=keep.id, sources=["s2"]))
    db_session.add(Citation(citing_id=keep.id, cited_id=drop.id, sources=["crossref"]))
    db_session.add(Citation(citing_id=drop.id, raw_reference="Unresolved raw ref"))
    await db_session.flush()
    # user paper state: user on both (starred only on drop), plus a second user only on drop
    other_user = await make_user(db_session, "second@example.com")
    db_session.add(UserPaperState(user_id=user.id, paper_id=keep.id, starred=False))
    db_session.add(UserPaperState(user_id=user.id, paper_id=drop.id, starred=True))
    db_session.add(UserPaperState(user_id=other_user.id, paper_id=drop.id))
    # aliases: drop has one already; drop's own id columns must become aliases of keep where
    # keep does not carry the same id itself (keep.pmid="111" != drop.pmid="222").
    db_session.add(PaperAlias(paper_id=drop.id, kind=IdKind.DOI, value="10.1/drop-old"))
    # exploration run + queue items + step timings on both papers
    run = ExplorationRun(seed_paper_id=drop.id, max_depth=2, state=ExplorationRunState.ACTIVE)
    db_session.add(run)
    await db_session.flush()  # run.id is a server default: only populated after flush
    keep_open = QueueItem(paper_id=keep.id, priority=10, depth=2, state=QueueItemState.QUEUED)
    drop_open = QueueItem(
        paper_id=drop.id,
        priority=50,
        depth=1,
        state=QueueItemState.RUNNING,
        current_step=StepName.PDF_SEARCH,
        started_at=datetime.now(UTC),
        exploration_run_id=run.id,
    )
    drop_done = QueueItem(paper_id=drop.id, priority=1, depth=0, state=QueueItemState.DONE)
    db_session.add_all([keep_open, drop_open, drop_done])
    db_session.add(
        StepTiming(
            queue_item_id=drop_open.id, paper_id=drop.id, step=StepName.RESOLVE, duration_ms=42
        )
    )
    await db_session.flush()

    keep_id, drop_id, other_id, run_id = keep.id, drop.id, other.id, run.id
    merged = await merge_papers(db_session, keep=keep_id, drop=drop_id)
    assert merged.id == keep_id

    # --- scalar fields: empty ones filled from drop, non-empty kept
    assert merged.title == "Keep title"
    assert merged.abstract == "Drop abstract"
    assert merged.venue == "Drop venue"
    assert merged.arxiv_id == "2101.00001"
    assert merged.s2_id == "a" * 40
    assert merged.pmid == "111"  # keep's own pmid is not overwritten
    assert merged.pmcid == "PMC1234567"
    assert merged.is_seed is True
    assert merged.min_depth == 0
    assert merged.citation_key == "keep2020keep"
    fs = merged.field_sources or {}
    assert fs["title"] == SourceName.S2
    assert fs["abstract"] == SourceName.CROSSREF
    assert fs["venue"] == SourceName.ARXIV

    # --- aliases: drop's external ids still resolve to keep
    aliases = {
        (row.kind, row.value)
        for row in (
            await db_session.execute(select(PaperAlias).where(PaperAlias.paper_id == keep_id))
        )
        .scalars()
        .all()
    }
    assert (IdKind.ARXIV, "2101.00001") not in aliases  # carried as keep's column now
    assert (IdKind.S2, "a" * 40) not in aliases
    assert (IdKind.PMCID, "PMC1234567") not in aliases
    assert (IdKind.PMID, "222") in aliases  # keep already has pmid "111"
    assert (IdKind.DOI, "10.1/drop-old") in aliases  # drop's pre-existing alias moved over

    # --- authors: duplicate A removed, B moved
    authors = (
        (
            await db_session.execute(
                select(Author.name)
                .join(PaperAuthor, PaperAuthor.author_id == Author.id)
                .where(PaperAuthor.paper_id == keep_id)
                .order_by(PaperAuthor.position)
            )
        )
        .scalars()
        .all()
    )
    assert list(authors) == ["Alice Smith", "Bob Jones"]

    # --- citations
    citations = (await db_session.execute(select(Citation))).scalars().all()
    edges = {(c.citing_id, c.cited_id) for c in citations if c.cited_id is not None}
    assert edges == {(keep_id, other_id), (other_id, keep_id)}
    # duplicate edges were merged into one row with unioned sources
    keep_other = next(c for c in citations if c.citing_id == keep_id and c.cited_id == other_id)
    assert set(keep_other.sources) == {"s2", "crossref"}
    # no self-citations
    assert all(not (c.citing_id == c.cited_id == keep_id) for c in citations)
    # the unresolved raw reference of drop now belongs to keep
    raw = [c for c in citations if c.cited_id is None]
    assert len(raw) == 1 and raw[0].citing_id == keep_id

    # --- artifacts moved
    artifact_papers = {
        row[0] for row in (await db_session.execute(select(Artifact.paper_id))).all()
    }
    assert drop_id not in artifact_papers
    assert keep_id in artifact_papers

    # --- user paper state: one row per user, starred OR-ed
    states = (
        (await db_session.execute(select(UserPaperState).where(UserPaperState.user_id == user.id)))
        .scalars()
        .all()
    )
    assert len(states) == 1 and states[0].paper_id == keep_id and states[0].starred is True
    other_state = (
        await db_session.execute(
            select(UserPaperState).where(UserPaperState.user_id == other_user.id)
        )
    ).scalar_one()
    assert other_state.paper_id == keep_id

    # --- queue items: the two open items merged into one (max priority, min depth)
    items = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == keep_id)))
        .scalars()
        .all()
    )
    open_items = [i for i in items if not i.state.is_terminal]
    assert len(open_items) == 1
    survivor = open_items[0]
    assert survivor.priority == 50
    assert survivor.depth == 1
    assert survivor.exploration_run_id == run.id
    assert survivor.state == QueueItemState.RUNNING  # progress of the dropped item kept
    assert survivor.current_step == StepName.PDF_SEARCH
    # the terminal item was repointed, not deleted
    assert any(i.state == QueueItemState.DONE for i in items)

    # --- exploration run, step timings, discovered_from
    # (populate_existing: the repoint is a Core UPDATE, which does not refresh the identity map)
    reloaded_run = (
        await db_session.execute(
            select(ExplorationRun)
            .where(ExplorationRun.id == run_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert reloaded_run.seed_paper_id == keep_id
    timings = (await db_session.execute(select(StepTiming))).scalars().all()
    assert {t.paper_id for t in timings} == {keep_id}
    discovered = (
        (await db_session.execute(select(Paper.discovered_from).where(Paper.id != keep_id)))
        .scalars()
        .all()
    )
    assert drop_id not in discovered
    assert all(d != drop_id for d in discovered)
    merged_self = (
        await db_session.execute(select(Paper.discovered_from).where(Paper.id == keep_id))
    ).scalar_one()
    assert merged_self is None  # keep discovered_from drop -> no self reference

    # --- drop row is gone, and nothing anywhere references it
    assert (
        await db_session.execute(select(func.count()).select_from(Paper).where(Paper.id == drop_id))
    ).scalar_one() == 0
    for table_name, columns in paper_foreign_keys().items():
        table = Base.metadata.tables[table_name]
        for column_name in columns:
            column = table.c[column_name]
            n = (
                await db_session.execute(
                    select(func.count()).select_from(table).where(column == drop_id)
                )
            ).scalar_one()
            assert n == 0, f"{table_name}.{column_name} still references the dropped paper"


@pytest.mark.db
async def test_merge_with_only_drop_having_open_queue_item(db_session: AsyncSession) -> None:
    keep = Paper(title="Keep", min_depth=3)
    drop = Paper(title="Drop", arxiv_id="2201.00001")
    db_session.add_all([keep, drop])
    await db_session.flush()
    item = QueueItem(
        paper_id=drop.id,
        priority=40,
        depth=1,
        state=QueueItemState.PARKED,
        kind=QueueItemKind.PROCESS,
    )
    db_session.add(item)
    await db_session.flush()
    keep_id, drop_id, item_id = keep.id, drop.id, item.id

    await merge_papers(db_session, keep=keep_id, drop=drop_id)
    reloaded = (
        await db_session.execute(select(QueueItem).where(QueueItem.id == item_id))
    ).scalar_one()
    assert reloaded.paper_id == keep_id
    assert reloaded.state == QueueItemState.PARKED
    assert reloaded.priority == 40


@pytest.mark.db
async def test_merge_paper_with_itself_rejected(db_session: AsyncSession) -> None:
    paper = Paper(title="Solo")
    db_session.add(paper)
    await db_session.flush()
    with pytest.raises(ValueError):
        await merge_papers(db_session, keep=paper.id, drop=paper.id)


@pytest.mark.db
async def test_merge_accepts_orm_objects_and_transfers_citation_key(
    db_session: AsyncSession,
) -> None:
    # keep has no citation key; drop's key moves to keep (drop's row is cleared first, so the
    # unique index does not collide with it).
    keep = Paper(title="Keep")
    drop = Paper(title="Drop paper", citation_key="doe2022drop", year=2022)
    db_session.add_all([keep, drop])
    await db_session.flush()
    await merge_papers(db_session, keep=keep, drop=drop)
    assert keep.citation_key == "doe2022drop"
    assert (
        await db_session.execute(select(func.count()).select_from(Paper).where(Paper.id == drop.id))
    ).scalar_one() == 0
