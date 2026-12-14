"""Review tests: dedup edges, the budget cap, and the currency/API shape.

Targets from the review focus: alias/exact-name mapping of *proposed* labels against the whole
vocabulary, the cap with new-label rows (``confidence=None``), duplicate proposals in one
output, merged-label names, and "new labels in the vocabulary do not stale other papers" plus
the API's ``analysis_outputs`` shape.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import ANALYSIS_ORDER, AnalysisSubstepName
from paperz.contracts.domain import LlmTask, SettingKey
from paperz.contracts.events import LabelCreated
from paperz.contracts.fakes import RecordingPublisher
from paperz.contracts.labels import DEFAULT_LABELLING_GUIDANCE
from paperz.labels.dedup import label_embedding_text
from paperz.llm.defaults import ensure_defaults
from paperz.models.labels import LabelAlias
from paperz.pipeline.steps.analyze.currency import analysis_output_staleness
from tests.test_label_substep import (
    ControlledEmbedLlm,
    all_labels,
    label_responder,
    make_analysis_ctx,
    make_fulltext_paper,
    make_label,
    make_substep,
    paper_label_rows,
    seed_classification_and_summary,
    set_setting,
    vec,
)

pytestmark = pytest.mark.db


async def test_proposal_named_like_an_existing_alias_maps_to_that_label_without_embed(
    db_session: AsyncSession,
) -> None:
    """A proposed new label whose normalized name equals an existing label's *alias*
    (case/whitespace-insensitive) must map to that label: no embedding, no creation."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    gnn = await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    db_session.add(LabelAlias(label_id=gnn.id, alias="Graph Neural Networks"))
    await db_session.flush()
    proposal = ("graph   neural networks", "whatever", "r")  # normalizes to the alias
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(new=[proposal])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    # The exact alias match short-circuits before any *label* embedding (the paper embedding
    # for the candidate ranking is computed, but no label text is embedded).
    assert all("GNNs" not in text and "Graph Neural Networks" not in text for text in llm.embedded)
    assert await all_labels(db_session) == [gnn]
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == gnn.id


async def test_proposal_named_like_a_merged_label_maps_to_the_survivor(
    db_session: AsyncSession,
) -> None:
    """A proposal whose name equals a *merged* label's name must resolve through ``merged_into``
    to the survivor — not create a second label with that name (the name was freed by the merge,
    but the resolution must still win)."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    survivor = await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    await make_label(db_session, "Old GNNs", "d", merged_into=survivor.id)
    proposal = ("old gnns", "d", "r")
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(new=[proposal])})
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher())

    await substep.run(ctx)

    labels = await all_labels(db_session)
    assert {label.name for label in labels} == {"GNNs", "Old GNNs"}  # nothing created
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == survivor.id


async def test_max_cap_drops_new_label_rows_last_but_still_creates_the_label(
    db_session: AsyncSession,
) -> None:
    """Budget = 2 with existing L1 (0.5) / L2 (0.9) plus a proposed new label (no confidence):
    the new-label assignment sorts last and is capped out of ``paper_labels`` — but the label
    itself is still created, with exactly one ``LabelCreated`` event."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    await set_setting(
        db_session,
        SettingKey.LABELS_LABELLING,
        {"guidance": DEFAULT_LABELLING_GUIDANCE, "max_labels_per_paper": 2, "version": 1},
    )
    l1 = await make_label(db_session, "L1", "d", embedding=vec(1.0))
    l2 = await make_label(db_session, "L2", "d", embedding=vec(0.9))
    proposal = ("Brand New", "A brand new topic.", "r")
    vectors = {label_embedding_text(proposal[0], proposal[1]): vec(0.0)}  # cosine 0 to both
    llm = ControlledEmbedLlm(
        {
            LlmTask.LABEL_PAPER: label_responder(
                existing=[("L1", 0.5, "r"), ("L2", 0.9, "r")], new=[proposal]
            )
        },
        vectors=vectors,
    )
    publisher = RecordingPublisher()
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, publisher)

    await substep.run(ctx)

    rows = await paper_label_rows(db_session, paper.id)
    assert {row.label_id for row in rows} == {l1.id, l2.id}  # the None-confidence row is capped out
    labels = await all_labels(db_session)
    assert {label.name for label in labels} == {"L1", "L2", "Brand New"}  # but it was created
    events = [e for e in publisher.events if isinstance(e, LabelCreated)]
    assert len(events) == 1 and events[0].name == "Brand New"


async def test_duplicate_proposals_in_one_output_create_a_single_label_and_event(
    db_session: AsyncSession,
) -> None:
    """The LLM proposes the same new label twice (different case/whitespace) in one output:
    the second proposal must hit the ON CONFLICT path (the in-memory name index is stale), reuse
    the row, and publish only one ``LabelCreated``."""
    await ensure_defaults(db_session)
    paper = await make_fulltext_paper(db_session)
    await seed_classification_and_summary(db_session, paper)
    gnn = await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    proposals = [("Quantum Stuff", "q", "r1"), ("quantum  stuff", "q2", "r2")]
    vectors = {
        label_embedding_text("Quantum Stuff", "q"): vec(0.0),
        label_embedding_text("quantum stuff", "q2"): vec(0.0),
    }
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(new=proposals)}, vectors=vectors)
    publisher = RecordingPublisher()
    substep = make_substep()
    ctx = make_analysis_ctx(db_session, paper.id, llm, publisher)

    await substep.run(ctx)

    labels = await all_labels(db_session)
    assert len(labels) == 2  # GNNs + exactly one "Quantum Stuff"
    created = next(label for label in labels if label.id != gnn.id)
    assert created.name == "Quantum Stuff"
    events = [e for e in publisher.events if isinstance(e, LabelCreated)]
    assert len(events) == 1 and events[0].label_id == created.id
    rows = await paper_label_rows(db_session, paper.id)
    assert len(rows) == 1 and rows[0].label_id == created.id


async def test_default_staleness_shape_and_new_label_does_not_stale_other_papers(
    db_session: AsyncSession,
) -> None:
    """(c) currency: the API's default ``analysis_output_staleness`` lists every sub-step of
    ``ANALYSIS_ORDER`` (the LABEL entry makes the paper page show label staleness), the explicit
    LABEL entry agrees with the sub-step's ``is_current``, and a new label appearing in the
    vocabulary does not stale *another* paper's labelling."""
    await ensure_defaults(db_session)
    paper1 = await make_fulltext_paper(db_session, "Paper one")
    paper2 = await make_fulltext_paper(db_session, "Paper two")
    for paper in (paper1, paper2):
        await seed_classification_and_summary(db_session, paper)
    await make_label(db_session, "GNNs", "d", embedding=vec(1.0))
    llm = ControlledEmbedLlm({LlmTask.LABEL_PAPER: label_responder(existing=[("GNNs", 0.9, "r")])})
    substep = make_substep()
    for paper in (paper1, paper2):
        await substep.run(make_analysis_ctx(db_session, paper.id, llm, RecordingPublisher()))

    # The API default (what admin/outputs.py iterates) lists every sub-step, LABEL included.
    states = await analysis_output_staleness(db_session, paper1.id)
    assert [s.substep for s in states] == list(ANALYSIS_ORDER)
    # The explicit LABEL entry agrees with the sub-step.
    label_states = await analysis_output_staleness(
        db_session, paper2.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert label_states[0].current and label_states[0].exists
    assert await substep.is_current(
        make_analysis_ctx(db_session, paper2.id, llm, RecordingPublisher())
    )
    # A new label in the vocabulary does not stale paper2's labelling (the version did not move).
    await make_label(db_session, "Fresh Label", "d")
    await db_session.flush()
    label_states = await analysis_output_staleness(
        db_session, paper2.id, substeps=(AnalysisSubstepName.LABEL,)
    )
    assert label_states[0].current
    assert await substep.is_current(
        make_analysis_ctx(db_session, paper2.id, llm, RecordingPublisher())
    )
