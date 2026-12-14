"""Candidate-union tests for :func:`paperz.labels.candidates.select_candidates` (follow-up round
2026-12-14): the union, without repeats and in this order, of (1) the top-``labels.top_k`` by
cosine similarity, (2) the whole-word text matches in title/abstract/TL;DR/contributions, and
(3) the top-``labels.top_k`` most used labels on library papers — plus "all of them, closest
first" while the vocabulary has at most ``top_k`` labels, and the matching rules (case-insensitive,
hyphens/underscores/repeated spaces as one space, names of 3 characters or fewer
case-sensitive).

Runs against the rolled-back ``db_session`` with a fake LLM whose ``embed`` returns vectors with
known cosines.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SettingKey
from paperz.contracts.labels import PaperLabelSource
from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.labels.candidates import select_candidates, text_matched_labels
from paperz.models.labels import Label, LabelAlias, PaperLabel
from paperz.models.papers import Paper
from tests.test_label_substep import (
    ControlledEmbedLlm,
    make_label,
    set_setting,
    vec,
)

pytestmark = pytest.mark.db


async def _paper(db: AsyncSession, title: str, *, abstract: str = "an abstract") -> Paper:
    paper = Paper(title=title, abstract=abstract, in_library=True)
    db.add(paper)
    await db.flush()
    return paper


async def _use(db: AsyncSession, paper: Paper, label: Label) -> None:
    db.add(PaperLabel(paper_id=paper.id, label_id=label.id, source=PaperLabelSource.LLM))
    await db.flush()


async def _candidates(
    db: AsyncSession,
    labels: list[Label],
    aliases: list[LabelAlias],
    llm: ControlledEmbedLlm,
    *,
    top_k: int,
    paper_embedding: list[float] | None = None,
    paper_texts: tuple[str, ...] = ("",),
) -> list[str]:
    async def get_embedding() -> list[float] | None:
        return paper_embedding

    out = await select_candidates(
        db,
        labels=labels,
        aliases=aliases,
        llm=llm,
        embed_model=DEFAULT_EMBED_MODEL,
        paper_embedding=get_embedding,
        top_k=top_k,
        paper_texts=paper_texts,
    )
    return [c.name for c in out]


async def test_small_vocabulary_sends_all_closest_first(db_session: AsyncSession) -> None:
    """At most ``top_k`` labels: all are sent, ordered by cosine similarity to the paper
    embedding (labels without an embedding sort last, by name)."""
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 150)
    l1 = await make_label(db_session, "L1", "d", embedding=vec(0.2))
    l2 = await make_label(db_session, "L2", "d", embedding=vec(0.9))
    l3 = await make_label(db_session, "L3", "d", embedding=vec(0.5))
    llm = ControlledEmbedLlm()
    names = await _candidates(
        db_session, [l1, l2, l3], [], llm, top_k=150, paper_embedding=vec(1.0)
    )
    assert names == ["L2", "L3", "L1"]


async def test_large_vocabulary_union_order_and_no_repeats(db_session: AsyncSession) -> None:
    """Above ``top_k``: top-K by similarity, then the text matches, then the most used — the
    union without repeats, in this order."""
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 2)
    sim_a = await make_label(db_session, "Sim A", "d", embedding=vec(0.99))
    sim_b = await make_label(db_session, "Sim B", "d", embedding=vec(0.90))
    sim_c = await make_label(db_session, "Sim C", "d", embedding=vec(0.80))  # not in top-2
    text = await make_label(db_session, "Graph Neural Networks", "d", embedding=vec(0.0))
    used = await make_label(db_session, "Used Label", "d", embedding=vec(0.0))
    other = await make_label(db_session, "Other", "d", embedding=vec(0.0))
    lib = await _paper(db_session, "Graph neural networks for molecules")
    await _use(db_session, lib, used)
    await _use(db_session, lib, other)
    # Sim C is also most-used but already... no: it is 3rd by similarity and not used -> excluded
    llm = ControlledEmbedLlm()
    names = await _candidates(
        db_session,
        [sim_a, sim_b, sim_c, text, used, other],
        [],
        llm,
        top_k=2,
        paper_embedding=vec(1.0),
        paper_texts=(lib.title or "",),
    )
    assert names == [
        "Sim A",
        "Sim B",
        "Graph Neural Networks",
        "Other",
        "Used Label",
    ]  # most-used tie -> by name


async def test_text_match_rules(db_session: AsyncSession) -> None:
    """Whole-word matching: case-insensitive; hyphens, underscores and repeated spaces count as
    one space; names of 3 characters or fewer match case-sensitively; partial words do not
    match."""
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 150)
    gnn = await make_label(db_session, "Graph-Neural Networks", "d")
    rnn = await make_label(db_session, "RNN", "d")
    bert = await make_label(db_session, "BERT", "d")
    partial = await make_label(db_session, "Neural Network", "d")  # singular: no match
    alias_label = await make_label(db_session, "Anything", "d")
    db_session.add(LabelAlias(label_id=alias_label.id, alias="contrastive_learning"))
    await db_session.flush()
    texts = ("Graph neural  networks and contrastive learning with rnn and Bert models",)
    matched = text_matched_labels(
        [gnn, rnn, bert, partial, alias_label],
        [LabelAlias(label_id=alias_label.id, alias="contrastive_learning")],
        texts,
    )
    # BERT (4 chars) matches "Bert" case-insensitively; RNN (3 chars) does not match the
    # lowercase "rnn"; "Neural Network" (singular) is not a whole-word match of "networks".
    assert [lab.name for lab in matched] == ["Anything", "BERT", "Graph-Neural Networks"]
    texts2 = ("RNN and BERT uppercase",)
    matched2 = text_matched_labels([rnn, bert], [], texts2)
    assert [lab.name for lab in matched2] == ["BERT", "RNN"]


async def test_text_match_via_alias_and_tldr_contributions(db_session: AsyncSession) -> None:
    label = await make_label(db_session, "Label", "d")
    db_session.add(LabelAlias(label_id=label.id, alias="Diffusion Models"))
    await db_session.flush()
    aliases = [LabelAlias(label_id=label.id, alias="Diffusion Models")]
    # the alias occurs in the TL;DR only
    matched = text_matched_labels(
        [label], aliases, ("Some title", "", "we study diffusion models", "a contribution")
    )
    assert [lab.name for lab in matched] == ["Label"]
    # whole words only: "diffusion models" inside "nondiffusion modelsx" does not match
    matched = text_matched_labels([label], aliases, ("nondiffusion modelsx",))
    assert matched == []


async def test_most_used_counts_non_rejected_library_rows_only(db_session: AsyncSession) -> None:
    await set_setting(db_session, SettingKey.LABELS_TOP_K, 1)
    used_lib = await make_label(db_session, "Used Lib", "d", embedding=vec(0.0))
    used_ref_only = await make_label(db_session, "Used Ref", "d", embedding=vec(0.0))
    rejected = await make_label(db_session, "Rejected", "d", embedding=vec(0.0))
    lib = await _paper(db_session, "lib")
    ref = Paper(title="ref", in_library=False)
    db_session.add(ref)
    await db_session.flush()
    await _use(db_session, lib, used_lib)
    await _use(db_session, await _paper(db_session, "lib2"), used_lib)
    await _use(db_session, ref, used_ref_only)
    await _use(db_session, lib, rejected)
    db_session.add(
        PaperLabel(
            paper_id=lib.id, label_id=rejected.id, source=PaperLabelSource.HUMAN, rejected=True
        )
    )
    await db_session.flush()
    top = await make_label(db_session, "Top Sim", "d", embedding=vec(1.0))
    llm = ControlledEmbedLlm()
    names = await _candidates(
        db_session,
        [top, used_lib, used_ref_only, rejected],
        [],
        llm,
        top_k=1,
        paper_embedding=vec(1.0),
        paper_texts=("nothing",),
    )
    # top-1 by similarity is "Top Sim"; the most-used top-1 is "Used Lib" (the reference-only and
    # the rejected one do not count)
    assert names == ["Top Sim", "Used Lib"]
