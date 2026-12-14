"""Tests for ``paperz.devtools.prune_labels``: the LLM-created labels no library paper uses are
deleted (with the labels merged into them, their aliases and their hidden rows on references);
labels a person created, touched on a paper or wrote a review page for are kept."""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.devtools.prune_labels import (
    KEPT_CREATED_BY_PERSON,
    KEPT_HUMAN_ROWS,
    KEPT_REVIEW_PAGE,
    KeptLabel,
    PrunedLabel,
    PruneReport,
    format_report,
    run,
)
from paperz.models.labels import Label, LabelAlias, PaperLabel
from paperz.models.papers import Paper
from paperz.models.reviews import ReviewPage
from tests.test_api_analysis_support import make_paper

pytestmark = pytest.mark.db


async def _label(
    db: AsyncSession,
    name: str,
    *,
    created_by: LabelCreatedBy = LabelCreatedBy.LLM,
    merged_into: uuid.UUID | None = None,
) -> Label:
    label = Label(name=name, created_by=created_by, merged_into=merged_into)
    db.add(label)
    await db.flush()
    return label


async def _assign(
    db: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
) -> None:
    db.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=source, rejected=rejected))
    await db.flush()


async def _existing(db: AsyncSession, *labels: Label) -> set[str]:
    ids = [label.id for label in labels]
    return set((await db.execute(select(Label.name).where(Label.id.in_(ids)))).scalars().all())


async def test_prunes_unused_llm_labels_and_keeps_the_rest(db_session: AsyncSession) -> None:
    library = await make_paper(db_session, "In the library")
    reference = await make_paper(db_session, "A reference", in_library=False)

    used = await _label(db_session, "Used Label")
    await _assign(db_session, library, used)
    reference_only = await _label(db_session, "Reference Only")
    await _assign(db_session, reference, reference_only)
    db_session.add(LabelAlias(label_id=reference_only.id, alias="ref only"))
    never_assigned = await _label(db_session, "Never Assigned")
    by_person = await _label(db_session, "Mine", created_by=LabelCreatedBy.USER)
    removed_by_person = await _label(db_session, "Removed By Me")
    await _assign(
        db_session, library, removed_by_person, source=PaperLabelSource.HUMAN, rejected=True
    )
    reviewed = await _label(db_session, "Reviewed")
    db_session.add(ReviewPage(label_id=reviewed.id, content_md="An essay."))
    await db_session.flush()

    live_before = len(
        (await db_session.execute(select(Label.id).where(Label.merged_into.is_(None)))).all()
    )
    report = await run(db_session, apply=True)

    assert await _existing(
        db_session,
        used,
        reference_only,
        never_assigned,
        by_person,
        removed_by_person,
        reviewed,
    ) == {"Used Label", "Mine", "Removed By Me", "Reviewed"}
    assert report.live_labels == live_before
    pruned = {label.name: label for label in report.pruned}
    assert {"Reference Only", "Never Assigned"} <= set(pruned)
    assert not {"Used Label", "Mine", "Removed By Me", "Reviewed"} & set(pruned)
    assert pruned["Reference Only"].assignments == 1
    assert pruned["Never Assigned"].assignments == 0
    kept = {label.name: label.reasons for label in report.kept}
    assert kept["Mine"] == (KEPT_CREATED_BY_PERSON,)
    assert kept["Removed By Me"] == (KEPT_HUMAN_ROWS,)
    assert kept["Reviewed"] == (KEPT_REVIEW_PAGE,)
    assert "Used Label" not in kept
    # The cascade removed the pruned label's alias and its hidden row on the reference.
    assert (
        await db_session.execute(select(LabelAlias).where(LabelAlias.alias == "ref only"))
    ).first() is None
    assert (
        await db_session.execute(select(PaperLabel).where(PaperLabel.paper_id == reference.id))
    ).first() is None

    second = await run(db_session, apply=True)
    assert second.pruned == []


async def test_labels_merged_into_a_pruned_label_go_with_it(db_session: AsyncSession) -> None:
    target = await _label(db_session, "Merge Target")
    duplicate = await _label(db_session, "Old Duplicate", merged_into=target.id)
    older = await _label(db_session, "Older Duplicate", merged_into=duplicate.id)

    report = await run(db_session, apply=True)

    assert await _existing(db_session, target, duplicate, older) == set()
    pruned = {label.name: label.merged for label in report.pruned}
    assert pruned["Merge Target"] == 2
    assert not {"Old Duplicate", "Older Duplicate"} & set(pruned)


async def test_a_merged_label_a_person_created_keeps_its_target(db_session: AsyncSession) -> None:
    target = await _label(db_session, "Merge Target")
    mine = await _label(
        db_session, "My Old Name", created_by=LabelCreatedBy.USER, merged_into=target.id
    )

    report = await run(db_session, apply=True)

    assert await _existing(db_session, target, mine) == {"Merge Target", "My Old Name"}
    assert "Merge Target" not in {label.name for label in report.pruned}
    kept = {label.name: label.reasons for label in report.kept}
    assert kept["Merge Target"] == (KEPT_CREATED_BY_PERSON,)
    assert "My Old Name" not in kept
    merged_into = (
        await db_session.execute(select(Label.merged_into).where(Label.id == mine.id))
    ).scalar_one()
    assert merged_into == target.id


async def test_rejected_llm_rows_do_not_count_as_library_use(db_session: AsyncSession) -> None:
    library = await make_paper(db_session, "In the library")
    label = await _label(db_session, "Rejected Suggestion")
    await _assign(db_session, library, label, rejected=True)

    report = await run(db_session, apply=False)

    assert "Rejected Suggestion" in {pruned.name for pruned in report.pruned}


def test_format_report_lists_pruned_and_kept_labels() -> None:
    report = PruneReport(
        applied=False,
        live_labels=3,
        used_labels=1,
        pruned=[PrunedLabel(name="Gone", merged=1, assignments=4)],
        kept=[KeptLabel(name="Mine", reasons=(KEPT_CREATED_BY_PERSON,))],
    )
    text = format_report(report)
    assert "DRY RUN" in text
    assert "pruned: 1 label(s) (+1 merged into them), 4 hidden assignment(s)" in text
    assert "- pruned 'Gone' (4 on references, +1 merged)" in text
    assert f"- kept 'Mine': {KEPT_CREATED_BY_PERSON}" in text
    assert "nothing was written" in text
