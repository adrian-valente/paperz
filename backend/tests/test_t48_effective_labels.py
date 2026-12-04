"""T48: one effective-label rule — agreement test (design §3 human overrides, §9.5 merges).

Sprint 4 T48 replaces the three private implementations of the "effective label" rule
(``labels/service.py``, ``reviews/queries.py``, ``graph/local.py``) with the shared SQL building
blocks of :mod:`paperz.labels.effective`. **No behaviour change**: this test pins, on a seeded
dataset, the current answers of all three callers —

- the labels service: ``papers_label_filter`` per label (papers carrying the label effectively,
  including labels merged into it) and ``attach_label_chips`` per paper (the effective labels,
  merged labels resolved to their target -- changed by the integrator at merge so the chips agree
  with the label filter and the graph: the sprint-3 E2E filtered by a label and found a paper
  whose chip still showed a label merged into it);
- the review queries: ``label_paper_rows`` per label, ``pending_labels`` and
  ``pending_label_count``;
- the graph: ``graph.local._effective_label_ids`` (per-paper label ids, merged labels resolved to
  their target).

Seeded dataset (the cases the sprint plan lists): a human add, an LLM row plus a human rejection,
a merged label (row still on the merged label), a chained merge (collapsed chain, row on the first
label) and a rejected-only row.

The test must pass unchanged before and after the refactor.
"""

from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.labels import LabelCreatedBy, PaperLabelSource
from paperz.graph.local import _effective_label_ids
from paperz.labels import service as label_service
from paperz.models.labels import Label, LabelPool, PaperLabel
from paperz.models.papers import Paper
from paperz.queue.service import list_item
from paperz.reviews.queries import label_paper_rows, pending_label_count, pending_labels
from tests.test_api_s2_support import make_paper

pytestmark = pytest.mark.db


async def _pool(db: AsyncSession) -> LabelPool:
    pool = LabelPool(name="Topics", description="T48 agreement pool")
    db.add(pool)
    await db.flush()
    return pool


async def _label(
    db: AsyncSession, pool: LabelPool, name: str, *, merged_into: UUID | None = None
) -> Label:
    label = Label(
        pool_id=pool.id,
        name=name,
        description=name,
        created_by=LabelCreatedBy.LLM,
        merged_into=merged_into,
    )
    db.add(label)
    await db.flush()
    return label


async def _paper_label(
    db: AsyncSession,
    paper: Paper,
    label: Label,
    *,
    source: PaperLabelSource = PaperLabelSource.LLM,
    rejected: bool = False,
) -> None:
    db.add(
        PaperLabel(
            paper_id=paper.id,
            label_id=label.id,
            source=source,
            rejected=rejected,
            confidence=0.9 if source is PaperLabelSource.LLM else None,
        )
    )
    await db.flush()


async def _fixture(db: AsyncSession) -> tuple[dict[str, Paper], dict[str, Label]]:
    """The seeded dataset.

    Labels: ``A`` (plain), ``B`` merged into ``C``, and a chained merge ``D``/``E`` both merged
    into ``F`` (the collapsed chain a real merge leaves behind).

    Papers:
    - ``human``: a human add on ``A`` — effective everywhere;
    - ``llm_rejected``: an LLM row on ``A`` plus a human rejection — not effective;
    - ``merged``: an LLM row on ``B`` (``B`` merged into ``C``) — reported under ``C`` by the graph,
      matched by the service filter of both ``B`` and ``C``;
    - ``chained``: an LLM row on ``D`` (``D`` -> ``F``) — reported under ``F``;
    - ``rejected_only``: a rejected human row on ``A`` alone — not effective.
    """
    pool = await _pool(db)
    label_a = await _label(db, pool, "alpha")
    label_c = await _label(db, pool, "gamma")
    label_b = await _label(db, pool, "beta", merged_into=label_c.id)
    label_f = await _label(db, pool, "zeta")
    label_e = await _label(db, pool, "epsilon", merged_into=label_f.id)
    label_d = await _label(db, pool, "delta", merged_into=label_f.id)

    papers = {
        name: await make_paper(db, title=name)
        for name in ("human", "llm_rejected", "merged", "chained", "rejected_only")
    }
    labels = {
        "A": label_a,
        "B": label_b,
        "C": label_c,
        "D": label_d,
        "E": label_e,
        "F": label_f,
    }
    await _paper_label(db, papers["human"], label_a, source=PaperLabelSource.HUMAN)
    await _paper_label(db, papers["llm_rejected"], label_a, source=PaperLabelSource.LLM)
    await _paper_label(
        db, papers["llm_rejected"], label_a, source=PaperLabelSource.HUMAN, rejected=True
    )
    await _paper_label(db, papers["merged"], label_b)
    await _paper_label(db, papers["chained"], label_d)
    await _paper_label(
        db, papers["rejected_only"], label_a, source=PaperLabelSource.HUMAN, rejected=True
    )
    await db.flush()
    return papers, labels


async def _papers_for_label(db: AsyncSession, label_id: UUID) -> set[UUID]:
    """The papers ``GET /papers?label_id=…`` returns (the service's label filter)."""
    rows = await db.execute(select(Paper.id).where(label_service.papers_label_filter(label_id)))
    return set(rows.scalars().all())


async def _chips(db: AsyncSession, papers: dict[str, Paper]) -> dict[str, set[UUID]]:
    """The label chips the library list attaches to each paper (effective labels, merged labels
    resolved to their target)."""
    items = [list_item(paper, []) for paper in papers.values()]
    items = await label_service.attach_label_chips(db, items)
    by_id = {item.id: item for item in items}
    return {
        name: {chip.label_id for chip in by_id[paper.id].labels} for name, paper in papers.items()
    }


async def _review_rows(db: AsyncSession, label_id: UUID) -> set[UUID]:
    return {row.paper.id for row in await label_paper_rows(db, label_id)}


async def test_t48_agreement_labels_service_filter(db_session: AsyncSession) -> None:
    papers, labels = await _fixture(db_session)
    expected = {
        "A": {"human"},  # the LLM+rejected and rejected-only rows do not count
        "B": {"merged"},  # a row on the merged label still matches the merged label's filter
        "C": {"merged"},  # … and the target's filter (B is merged into C)
        "D": {"chained"},
        "E": set(),  # the row is on D, not on E
        "F": {"chained"},  # D and E are merged into F
    }
    for name, label in labels.items():
        found = await _papers_for_label(db_session, label.id)
        assert found == {papers[p].id for p in expected[name]}, f"label {name}"


async def test_t48_agreement_labels_service_chips(db_session: AsyncSession) -> None:
    papers, labels = await _fixture(db_session)
    chips = await _chips(db_session, papers)
    expected = {
        "human": {labels["A"].id},
        "llm_rejected": set(),
        "merged": {labels["C"].id},  # the row is on B, merged into C: the chip shows C
        "chained": {labels["F"].id},  # D -> E -> F
        "rejected_only": set(),
    }
    assert chips == expected


async def test_t48_agreement_review_queries(db_session: AsyncSession) -> None:
    papers, labels = await _fixture(db_session)
    expected = {
        "A": {"human"},
        "B": {"merged"},
        "C": set(),  # label_paper_rows is row-level: no row carries C
        "D": {"chained"},
        "E": set(),
        "F": set(),
    }
    for name, label in labels.items():
        found = await _review_rows(db_session, label.id)
        assert found == {papers[p].id for p in expected[name]}, f"label {name}"
    # Pending labels: non-merged labels with at least one effective row (no page -> everything
    # is pending): only A — B and D are merged away.
    pending = await pending_labels(db_session)
    assert {label.name for label in pending} == {"alpha"}
    assert await pending_label_count(db_session) == 1


async def test_t48_agreement_graph_label_ids(db_session: AsyncSession) -> None:
    papers, labels = await _fixture(db_session)
    paper_ids = [paper.id for paper in papers.values()]
    effective = await _effective_label_ids(db_session, paper_ids)
    expected = {
        "human": {labels["A"].id},
        "llm_rejected": set(),
        "merged": {labels["C"].id},  # resolved to the merge target
        "chained": {labels["F"].id},  # resolved through the chain to the final target
        "rejected_only": set(),
    }
    for name, paper in papers.items():
        assert set(effective.get(paper.id, [])) == expected[name], f"paper {name}"
