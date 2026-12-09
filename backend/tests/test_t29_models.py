"""Model tests for the label and review schema (migration 0012): label/review tables, constraints,
cascades, the ``queue_items.analysis_substeps`` column and the ``llm_usage.label_id`` FK.

Each test runs inside the ``db_session`` fixture's transaction, which is rolled back after the
test, so nothing here persists.
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisSubstepName
from paperz.contracts.domain import LlmTask, QueueItemKind, QueueItemState, UserRole
from paperz.contracts.labels import (
    LabelCreatedBy,
    PaperLabelSource,
    ReviewAuthor,
    ReviewTrigger,
)
from paperz.contracts.llm import EMBEDDING_DIM
from paperz.models.labels import Label, LabelAlias, LabelPool, PaperLabel, PaperPoolLabeling
from paperz.models.llm import LlmUsage
from paperz.models.papers import Paper
from paperz.models.queue import QueueItem
from paperz.models.reviews import ReviewBuildRun, ReviewPage, ReviewPageRevision
from paperz.models.users import User

EXPECTED_T29_TABLES = {
    "label_pools",
    "labels",
    "label_aliases",
    "paper_labels",
    "paper_pool_labelings",
    "review_pages",
    "review_page_revisions",
    "review_build_runs",
}


async def make_user(db_session: AsyncSession, email: str = "alice@example.com") -> User:
    user = User(
        email=email, password_hash="argon2id$placeholder", name="Alice", role=UserRole.ADMIN
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def make_paper(db_session: AsyncSession, title: str = "A paper", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    db_session.add(paper)
    await db_session.flush()
    return paper


async def make_pool(db_session: AsyncSession, name: str = "Topics", **kwargs: Any) -> LabelPool:
    pool = LabelPool(name=name, description=f"{name} pool", guidance="Be precise", **kwargs)
    db_session.add(pool)
    await db_session.flush()
    return pool


async def make_label(
    db_session: AsyncSession, pool: LabelPool, name: str = "Graph neural networks", **kwargs: Any
) -> Label:
    label = Label(
        pool_id=pool.id,
        name=name,
        description="GNNs",
        embedding=[0.01 * i for i in range(EMBEDDING_DIM)],
        embedding_model="mistral/mistral-embed",
        created_by=LabelCreatedBy.LLM,
        **kwargs,
    )
    db_session.add(label)
    await db_session.flush()
    return label


@pytest.mark.db
async def test_t29_tables_exist_with_expected_indexes(db_session: AsyncSession) -> None:
    result = await db_session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    )
    assert set(result.scalars()) >= EXPECTED_T29_TABLES

    result = await db_session.execute(
        text(
            "SELECT t.relname AS table_name, i.relname AS index_name, ix.indisunique, "
            "       ix.indpred IS NOT NULL AS is_partial, am.amname "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "JOIN pg_am am ON am.oid = i.relam "
            "WHERE n.nspname = 'public' AND t.relname IN "
            "('label_pools', 'labels', 'label_aliases', 'paper_labels', 'paper_pool_labelings', "
            " 'review_pages', 'review_page_revisions', 'review_build_runs', 'queue_items', "
            " 'llm_usage')"
        )
    )
    indexes = {str(row[1]): row for row in result}
    # Partial unique indexes (case-insensitive name uniqueness, human-removal key).
    for name in (
        "uq_label_pools_name",
        "uq_labels_pool_name",
        "uq_label_aliases_pool_alias",
        "uq_paper_labels_paper_label_source",
        "uq_paper_pool_labelings_paper_pool",
    ):
        assert indexes[name][2], name  # unique
    assert indexes["uq_label_pools_name"][3], "uq_label_pools_name must be partial"
    assert indexes["uq_labels_pool_name"][3], "uq_labels_pool_name must be partial"
    # HNSW embedding index on labels, cosine ops.
    assert indexes["ix_labels_embedding"][4] == "hnsw"
    # Label-page and paper-page lookups.
    assert "ix_paper_labels_label_id" in indexes
    assert "ix_paper_labels_paper_id" in indexes
    # queue_items.analysis_substeps and llm_usage.label_id exist as columns.
    columns = {
        str(row[0])
        for row in (
            await db_session.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'queue_items'"
                )
            )
        )
    }
    assert "analysis_substeps" in columns
    fk = (
        await db_session.execute(
            text(
                "SELECT confdeltype FROM pg_constraint c "
                "JOIN pg_class t ON t.oid = c.conrelid "
                "JOIN pg_namespace n ON n.oid = t.relnamespace "
                "WHERE n.nspname = 'public' AND t.relname = 'llm_usage' "
                "AND c.conname = 'fk_llm_usage_label_id_labels'"
            )
        )
    ).scalar_one()
    # confdeltype 'n' = SET NULL (pg "char" comes back as bytes via asyncpg).
    assert (fk if isinstance(fk, bytes) else str(fk).encode()) == b"n"
    assert "ix_llm_usage_label_id" in indexes


@pytest.mark.db
async def test_t29_round_trip(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    paper = await make_paper(db_session, title="Graph neural networks")
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, created_from_paper_id=paper.id)
    other_pool = await make_pool(db_session, name="Organisms")
    other_label = await make_label(db_session, other_pool, name="Monocytes")

    alias = LabelAlias(label_id=label.id, pool_id=pool.id, alias="GNN")
    llm_row = PaperLabel(
        paper_id=paper.id,
        label_id=label.id,
        source=PaperLabelSource.LLM,
        confidence=0.9,
        rationale="uses a GNN",
        model="mistral/mistral-large-4",
        prompt_version="label_paper/v1|basis=full_text",
    )
    # A human removal coexists with the LLM row (unique per (paper, label, source)).
    human_row = PaperLabel(
        paper_id=paper.id,
        label_id=other_label.id,
        source=PaperLabelSource.HUMAN,
        rejected=True,
    )
    labeling = PaperPoolLabeling(
        paper_id=paper.id,
        pool_id=pool.id,
        model="mistral/mistral-large-4",
        prompt_version="label_paper/v1|basis=full_text",
        pool_version=1,
    )
    page = ReviewPage(
        label_id=label.id,
        content_md="# Review\n\nSee [@smith2021graph].",
        updated_by_llm=True,
        last_built_at=datetime.now(UTC),
        built_through=datetime.now(UTC),
        needs_full_rebuild=False,
    )
    revision = ReviewPageRevision(
        label_id=label.id,
        content_md="# Review\n\nSee [@smith2021graph].",
        author=ReviewAuthor.LLM,
        trigger=ReviewTrigger.NIGHTLY,
        model="mistral/mistral-large-4",
    )
    human_revision = ReviewPageRevision(
        label_id=label.id,
        content_md="# Review (edited)",
        author=ReviewAuthor.USER,
        user_id=user.id,
        trigger=ReviewTrigger.EDIT,
    )
    run = ReviewBuildRun(
        trigger=ReviewTrigger.NIGHTLY, labels_built=3, labels_failed=0, cost_usd=Decimal("0.42")
    )
    item = QueueItem(
        paper_id=paper.id,
        kind=QueueItemKind.REPROCESS,
        analysis_substeps=[AnalysisSubstepName.LABEL],
        state=QueueItemState.QUEUED,
    )
    usage = LlmUsage(
        task=LlmTask.REVIEW_UPDATE,
        model="mistral/mistral-large-4",
        input_tokens=100,
        output_tokens=50,
        cost_usd=Decimal("0.01"),
        paper_id=paper.id,
        label_id=label.id,
    )
    db_session.add_all(
        [alias, llm_row, human_row, labeling, page, revision, human_revision, run, item, usage]
    )
    await db_session.flush()

    ids = (
        label.id,
        other_label.id,
        alias.id,
        llm_row.id,
        human_row.id,
        labeling.id,
        page.label_id,
        revision.id,
        run.id,
        item.id,
        usage.id,
    )
    paper_id, pool_id, user_id = paper.id, pool.id, user.id
    db_session.expire_all()

    loaded_label = (await db_session.execute(select(Label).where(Label.id == ids[0]))).scalar_one()
    assert loaded_label.created_by == LabelCreatedBy.LLM
    assert loaded_label.created_from_paper_id == paper_id
    assert loaded_label.embedding is not None and len(loaded_label.embedding) == EMBEDDING_DIM
    assert loaded_label.embedding_model == "mistral/mistral-embed"

    loaded_alias = (
        await db_session.execute(select(LabelAlias).where(LabelAlias.id == ids[2]))
    ).scalar_one()
    assert loaded_alias.alias == "GNN" and loaded_alias.pool_id == pool_id

    loaded_llm = (
        await db_session.execute(select(PaperLabel).where(PaperLabel.id == ids[3]))
    ).scalar_one()
    assert loaded_llm.source == PaperLabelSource.LLM
    assert loaded_llm.rejected is False
    assert loaded_llm.confidence == 0.9

    loaded_human = (
        await db_session.execute(select(PaperLabel).where(PaperLabel.id == ids[4]))
    ).scalar_one()
    assert loaded_human.source == PaperLabelSource.HUMAN
    assert loaded_human.rejected is True

    loaded_labeling = (
        await db_session.execute(select(PaperPoolLabeling).where(PaperPoolLabeling.id == ids[5]))
    ).scalar_one()
    assert loaded_labeling.stale is False
    assert loaded_labeling.pool_version == 1
    assert loaded_labeling.labelled_at is not None

    loaded_page = (
        await db_session.execute(select(ReviewPage).where(ReviewPage.label_id == ids[6]))
    ).scalar_one()
    assert loaded_page.content_md.startswith("# Review")
    assert loaded_page.updated_by_llm is True
    assert loaded_page.updated_by_user_id is None
    assert loaded_page.built_through is not None

    loaded_revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision)
                .where(ReviewPageRevision.label_id == ids[6])
                .order_by(ReviewPageRevision.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert [r.trigger for r in loaded_revisions] == [ReviewTrigger.NIGHTLY, ReviewTrigger.EDIT]
    assert loaded_revisions[1].author == ReviewAuthor.USER
    assert loaded_revisions[1].user_id == user_id

    loaded_run = (
        await db_session.execute(select(ReviewBuildRun).where(ReviewBuildRun.id == ids[8]))
    ).scalar_one()
    assert loaded_run.trigger == ReviewTrigger.NIGHTLY
    assert loaded_run.labels_built == 3
    assert loaded_run.cost_usd == Decimal("0.42")
    assert loaded_run.finished_at is None

    loaded_item = (
        await db_session.execute(select(QueueItem).where(QueueItem.id == ids[9]))
    ).scalar_one()
    assert loaded_item.analysis_substeps == [AnalysisSubstepName.LABEL]

    loaded_usage = (
        await db_session.execute(select(LlmUsage).where(LlmUsage.id == ids[10]))
    ).scalar_one()
    assert loaded_usage.label_id == label.id
    assert loaded_usage.task == LlmTask.REVIEW_UPDATE


@pytest.mark.db
async def test_queue_item_analysis_substeps_null_means_all(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    item = QueueItem(paper_id=paper.id)
    db_session.add(item)
    await db_session.flush()
    item_id = item.id
    db_session.expire_all()
    loaded = (
        await db_session.execute(select(QueueItem).where(QueueItem.id == item_id))
    ).scalar_one()
    assert loaded.analysis_substeps is None
    assert loaded.steps is None


@pytest.mark.db
async def test_label_name_unique_per_pool_case_insensitive(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    other_pool = await make_pool(db_session, name="Other")
    await make_label(db_session, pool, name="GNNs")
    # Exact duplicate in the same pool.
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await make_label(db_session, pool, name="GNNs")
    # Case-insensitive duplicate in the same pool.
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await make_label(db_session, pool, name="gnns")
    # Same name in another pool is fine.
    await make_label(db_session, other_pool, name="GNNs")
    # A merged label frees its name (partial index excludes merged labels).
    merged = await make_label(db_session, pool, name="RNNs")
    target = await make_label(db_session, pool, name="Recurrent nets")
    merged.merged_into = target.id
    await db_session.flush()
    await make_label(db_session, pool, name="rnns")


@pytest.mark.db
async def test_pool_name_unique_among_non_archived(db_session: AsyncSession) -> None:
    await make_pool(db_session, name="Topics")
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            await make_pool(db_session, name="topics")
    # Archiving frees the name. (Migration 0015 seeds a "My labels" pool, so select by name.)
    pool = (
        (await db_session.execute(select(LabelPool).where(LabelPool.name == "Topics")))
        .scalars()
        .one()
    )
    pool.archived_at = datetime.now(UTC)
    await db_session.flush()
    await make_pool(db_session, name="TOPICS")


@pytest.mark.db
async def test_alias_unique_per_pool_case_insensitive(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    other_pool = await make_pool(db_session, name="Other")
    label = await make_label(db_session, pool, name="GNNs")
    other_label = await make_label(db_session, other_pool, name="GNNs too")
    db_session.add(LabelAlias(label_id=label.id, pool_id=pool.id, alias="Graph nets"))
    await db_session.flush()
    # Same alias (any case) in the same pool, on another label, is rejected.
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(LabelAlias(label_id=label.id, pool_id=pool.id, alias="graph NETS"))
            await db_session.flush()
    # The same alias in another pool is fine.
    db_session.add(LabelAlias(label_id=other_label.id, pool_id=other_pool.id, alias="Graph nets"))
    await db_session.flush()


@pytest.mark.db
async def test_paper_labels_one_row_per_paper_label_source(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool)
    db_session.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.LLM))
    db_session.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.HUMAN))
    await db_session.flush()
    # A second llm row for the same (paper, label) is rejected...
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.LLM)
            )
            await db_session.flush()
    # ...and so is a second human row: the human removal *replaces* it (rejected=true), keeping
    # the llm row next to it ("LLM suggested, you removed").
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(
                PaperLabel(
                    paper_id=paper.id,
                    label_id=label.id,
                    source=PaperLabelSource.HUMAN,
                    rejected=True,
                )
            )
            await db_session.flush()
    human_row = (
        await db_session.execute(
            select(PaperLabel).where(
                PaperLabel.paper_id == paper.id, PaperLabel.source == PaperLabelSource.HUMAN
            )
        )
    ).scalar_one()
    human_row.rejected = True
    await db_session.flush()
    rows = (
        (await db_session.execute(select(PaperLabel).where(PaperLabel.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert {(r.source, r.rejected) for r in rows} == {
        (PaperLabelSource.LLM, False),
        (PaperLabelSource.HUMAN, True),
    }


@pytest.mark.db
async def test_paper_pool_labeling_unique_per_paper_pool(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    pool = await make_pool(db_session)
    db_session.add(PaperPoolLabeling(paper_id=paper.id, pool_id=pool.id))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(PaperPoolLabeling(paper_id=paper.id, pool_id=pool.id))
            await db_session.flush()


@pytest.mark.db
async def test_label_delete_cascades_and_sets_llm_usage_null(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    paper = await make_paper(db_session)
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool)
    db_session.add_all(
        [
            LabelAlias(label_id=label.id, pool_id=pool.id, alias="GNN"),
            PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.LLM),
            PaperPoolLabeling(paper_id=paper.id, pool_id=pool.id),
            ReviewPage(label_id=label.id, content_md="# x", updated_by_user_id=user.id),
            ReviewPageRevision(
                label_id=label.id,
                content_md="# x",
                author=ReviewAuthor.USER,
                user_id=user.id,
                trigger=ReviewTrigger.EDIT,
            ),
            LlmUsage(
                task=LlmTask.REVIEW_UPDATE,
                model="m",
                input_tokens=1,
                output_tokens=1,
                label_id=label.id,
            ),
        ]
    )
    await db_session.flush()
    paper_id, label_id = paper.id, label.id
    usage_id = (
        (await db_session.execute(select(LlmUsage).where(LlmUsage.label_id == label_id)))
        .scalar_one()
        .id
    )

    await db_session.delete(label)
    await db_session.flush()

    for table in (
        "labels",
        "label_aliases",
        "paper_labels",
        "review_pages",
        "review_page_revisions",
    ):
        col = "id" if table == "labels" else "label_id"
        count = (
            await db_session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {col} = :id"), {"id": label_id}
            )
        ).scalar_one()
        assert count == 0, table
    # The labelling record belongs to the (paper, pool) pair, not the label: it survives.
    assert (
        await db_session.execute(
            text("SELECT count(*) FROM paper_pool_labelings WHERE paper_id = :id"),
            {"id": paper_id},
        )
    ).scalar_one() == 1
    # llm_usage.label_id is SET NULL, the row survives.
    assert (
        await db_session.execute(
            text("SELECT label_id FROM llm_usage WHERE id = :id"), {"id": usage_id}
        )
    ).scalar_one() is None


@pytest.mark.db
async def test_paper_delete_cascades_labels_and_labelings(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    other = await make_paper(db_session, title="Other")
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, created_from_paper_id=paper.id)
    db_session.add_all(
        [
            PaperLabel(paper_id=paper.id, label_id=label.id),
            PaperPoolLabeling(paper_id=paper.id, pool_id=pool.id),
        ]
    )
    await db_session.flush()
    paper_id = paper.id

    await db_session.delete(paper)
    await db_session.flush()

    assert (
        await db_session.execute(
            text("SELECT count(*) FROM paper_labels WHERE paper_id = :id"), {"id": paper_id}
        )
    ).scalar_one() == 0
    assert (
        await db_session.execute(
            text("SELECT count(*) FROM paper_pool_labelings WHERE paper_id = :id"),
            {"id": paper_id},
        )
    ).scalar_one() == 0
    # created_from_paper_id is SET NULL on the label, which survives.
    assert (
        await db_session.execute(
            text("SELECT created_from_paper_id FROM labels WHERE id = :id"), {"id": label.id}
        )
    ).scalar_one() is None
    assert (await db_session.execute(select(Paper).where(Paper.id == other.id))).scalar_one()


@pytest.mark.db
async def test_pool_delete_cascades_labels_and_pages(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool)
    db_session.add_all(
        [
            LabelAlias(label_id=label.id, pool_id=pool.id, alias="GNN"),
            ReviewPage(label_id=label.id, content_md="# x"),
            ReviewPageRevision(
                label_id=label.id,
                content_md="# x",
                author=ReviewAuthor.LLM,
                trigger=ReviewTrigger.NIGHTLY,
            ),
        ]
    )
    await db_session.flush()
    pool_id, label_id = pool.id, label.id

    await db_session.delete(pool)
    await db_session.flush()

    for table in ("labels", "label_aliases", "review_pages", "review_page_revisions"):
        col = "label_id" if table != "labels" else "id"
        assert (
            await db_session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {col} = :id"), {"id": label_id}
            )
        ).scalar_one() == 0, table
    assert (
        await db_session.execute(
            text("SELECT count(*) FROM label_pools WHERE id = :id"), {"id": pool_id}
        )
    ).scalar_one() == 0


@pytest.mark.db
async def test_user_delete_sets_null_on_review_rows(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool)
    db_session.add_all(
        [
            ReviewPage(label_id=label.id, content_md="# x", updated_by_user_id=user.id),
            ReviewPageRevision(
                label_id=label.id,
                content_md="# x",
                author=ReviewAuthor.USER,
                user_id=user.id,
                trigger=ReviewTrigger.EDIT,
            ),
        ]
    )
    await db_session.flush()
    user_id = user.id

    await db_session.delete(user)
    await db_session.flush()

    assert (
        await db_session.execute(
            text("SELECT updated_by_user_id FROM review_pages WHERE label_id = :id"),
            {"id": label.id},
        )
    ).scalar_one() is None
    revision_user = (
        await db_session.execute(
            text("SELECT user_id, author FROM review_page_revisions WHERE label_id = :id"),
            {"id": label.id},
        )
    ).one()
    assert revision_user[0] is None
    assert revision_user[1] == ReviewAuthor.USER.value
    assert (
        await db_session.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none() is None
