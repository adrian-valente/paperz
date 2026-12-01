"""T34 tests: the review build engine — selection, incremental vs full builds, the auto-full
rule, clustering, citation-key stripping, the human-edit race, revisions, run bookkeeping,
events, costs and ``LlmUnavailable`` (design §6.8; planning/2026-11-30-sprint-3.md T34).

All tests use the LLM fake, the in-memory prompt repo with the shipped templates and a frozen
clock — no network, no real LLM, no sleeping.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import LlmTask
from paperz.contracts.events import ReviewBuildChanged, ReviewPageUpdated
from paperz.contracts.fakes import FakeLlmClient, LlmCall, RecordingPublisher
from paperz.contracts.labels import (
    REVIEW_CLUSTER_MAX_PAPERS,
    PaperLabelSource,
    ReviewAuthor,
    ReviewBuildMode,
    ReviewBuildState,
    ReviewTrigger,
)
from paperz.contracts.llm import LlmError, LlmMessage
from paperz.models.labels import Label
from paperz.models.papers import Paper
from paperz.models.reviews import ReviewBuildRun, ReviewPage, ReviewPageRevision
from paperz.reviews import service
from paperz.reviews.citations import strip_unknown_citations
from paperz.reviews.cluster import ClusterPaper, cluster_papers
from paperz.reviews.engine import ReviewEngine, estimate_rebuild, resolve_build_mode
from paperz.reviews.queries import pending_label_count, pending_labels
from paperz.schemas.llm_outputs_labels import (
    ReviewUpdateOutput,
)
from tests.test_t34_support import (
    FROZEN_NOW,
    Clock,
    FakeDeferrer,
    add_paper_label,
    basis_vector,
    make_edge,
    make_label,
    make_page,
    make_paper,
    make_pool,
    make_run,
    make_summary,
    make_user,
    mixed_vector,
    prompt_texts,
    review_prompts,
)
from tests.test_t34_support import (
    clock as clock,  # fixture re-export
)
from tests.test_t34_support import (
    db_sm as db_sm,  # fixture re-export
)
from tests.test_t34_support import (
    engine as engine,  # fixture re-export
)
from tests.test_t34_support import (
    llm as llm,  # fixture re-export
)
from tests.test_t34_support import (
    publisher as publisher,  # fixture re-export
)

pytestmark = pytest.mark.db


def _expire(db_session: AsyncSession) -> None:
    """The engine writes through its own sessions; expire the review rows in the test session's
    identity map so reads see the engine's changes (only those — expiring everything would make
    unrelated attribute access lazy-load synchronously)."""
    for obj in list(db_session.identity_map.values()):
        if isinstance(obj, (ReviewBuildRun, ReviewPage, ReviewPageRevision)):
            db_session.expire(obj)


async def _setup_label_with_papers(
    db_session: AsyncSession,
    n: int,
    *,
    labelled_at: datetime | None = None,
    with_summaries: bool = True,
    embeddings: list[list[float]] | None = None,
    pad: int = 0,
    pool_name: str = "Topics",
    prefix: str = "p",
) -> tuple[Label, list[Paper]]:
    """A pool + label + ``n`` papers (keys p1..pn, optionally zero-padded) labelled at
    ``labelled_at``."""
    pool = await make_pool(db_session, pool_name)
    label = await make_label(db_session, pool, "diffusion", description="Diffusion models")
    papers = []
    for i in range(1, n + 1):
        embedding = embeddings[i - 1] if embeddings else None
        key = f"{prefix}{i:0{pad}d}" if pad else f"{prefix}{i}"
        paper = await make_paper(db_session, key, title=f"Paper {i}", embedding=embedding)
        if with_summaries:
            await make_summary(db_session, paper, tldr=f"Tldr {i}.")
        await add_paper_label(db_session, paper, label, at=labelled_at or FROZEN_NOW)
        papers.append(paper)
    return label, papers


# --------------------------------------------------------------------------- selection


async def test_pending_labels_selection(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    fresh = await make_label(db_session, pool, "fresh")
    covered = await make_label(db_session, pool, "covered")
    flagged = await make_label(db_session, pool, "flagged")
    merged_target = await make_label(db_session, pool, "merged-target")
    merged = await make_label(db_session, pool, "merged", merged_into=merged_target.id)
    other_pool = await make_pool(db_session, "Other")
    other_pool_label = await make_label(db_session, other_pool, "other")
    p = await make_paper(db_session, "pa")
    await make_summary(db_session, p)

    old = FROZEN_NOW - timedelta(days=2)
    # covered: labelled before its built_through -> not pending
    await add_paper_label(db_session, p, covered, at=old)
    await make_page(db_session, covered, built_through=FROZEN_NOW - timedelta(days=1))
    # fresh: labelled after (no page) -> pending
    await add_paper_label(db_session, p, fresh, at=FROZEN_NOW)
    # flagged: needs_full_rebuild -> pending even though covered
    await add_paper_label(db_session, p, flagged, at=old)
    await make_page(db_session, flagged, built_through=FROZEN_NOW, needs_full_rebuild=True)
    # merged label: never pending
    await add_paper_label(db_session, p, merged, at=FROZEN_NOW)
    # rejected (human removal) does not count
    rejected_label = await make_label(db_session, pool, "rejected")
    await add_paper_label(
        db_session, p, rejected_label, source=PaperLabelSource.HUMAN, rejected=True, at=FROZEN_NOW
    )
    # human-added (non-rejected) counts
    human_label = await make_label(db_session, pool, "human-added")
    await add_paper_label(db_session, p, human_label, source=PaperLabelSource.HUMAN, at=FROZEN_NOW)
    # other pool's label also pending (selection is global)
    await add_paper_label(db_session, p, other_pool_label, at=FROZEN_NOW)

    pending = {label.id for label in await pending_labels(db_session)}
    assert fresh.id in pending
    assert flagged.id in pending
    assert human_label.id in pending
    assert other_pool_label.id in pending
    assert covered.id not in pending
    assert rejected_label.id not in pending
    assert merged.id not in pending
    assert await pending_label_count(db_session) == len(pending)


async def test_merged_label_is_never_pending(db_session: AsyncSession) -> None:
    pool = await make_pool(db_session)
    target = await make_label(db_session, pool, "target")
    merged = await make_label(db_session, pool, "merged", merged_into=target.id)
    p = await make_paper(db_session, "pm")
    await make_summary(db_session, p)
    await add_paper_label(db_session, p, merged, at=FROZEN_NOW)
    assert await pending_labels(db_session) == []


# --------------------------------------------------------------------------- incremental build


async def test_incremental_build_writes_page_revision_watermark_and_events(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    publisher: RecordingPublisher,
    clock: Clock,
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 2)
    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state == ReviewBuildState.DONE
    assert result.cost_usd == pytest.approx(0.001)  # one fake call at cost_per_call
    assert result.revision_id is not None

    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page is not None
    assert page.content_md == "# Review\n\nUpdated by the librarian."
    assert page.updated_by_llm is True and page.updated_by_user_id is None
    assert page.built_through == FROZEN_NOW  # newest labelled_at included
    assert page.last_built_at == FROZEN_NOW
    assert page.needs_full_rebuild is False

    revisions = (await db_session.execute(select(ReviewPageRevision))).scalars().all()
    assert len(revisions) == 1
    revision = revisions[0]
    assert revision.id == result.revision_id
    assert revision.author == ReviewAuthor.LLM
    assert revision.trigger == ReviewTrigger.NIGHTLY
    assert revision.model == llm.model
    assert revision.content_md == page.content_md

    # every LLM call carried label_id (the llm_usage attribution)
    assert [call.label_id for call in llm.calls] == [label.id]
    assert llm.calls[0].task == LlmTask.REVIEW_UPDATE
    # the prompt carries the new papers and only allowed citation keys
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "[@p1]" in prompt and "[@p2]" in prompt
    assert "Tldr 1." in prompt and "Diffusion models" in prompt  # label description

    # events: per-label DONE + page updated
    states = [(e.label_id, e.state) for e in publisher.events if isinstance(e, ReviewBuildChanged)]
    assert (label.id, ReviewBuildState.DONE) in states
    updates = [e for e in publisher.events if isinstance(e, ReviewPageUpdated)]
    assert len(updates) == 1 and updates[0].label_id == label.id
    assert updates[0].revision_id == result.revision_id
    assert updates[0].author == ReviewAuthor.LLM


async def test_incremental_prompt_carries_typed_edges_and_allowed_keys(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    label, papers = await _setup_label_with_papers(db_session, 3)
    await make_edge(db_session, papers[0], papers[1], types=("supports",))
    await make_edge(db_session, papers[1], papers[2], types=("contradicts", "background"))
    run = await make_run(db_session)
    await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "[@p1] -> [@p2]: supports" in prompt
    assert "[@p2] -> [@p3]: background, contradicts" in prompt
    assert "[@p3] -> [@p1]" not in prompt  # no edge that way
    # allowed-keys list contains exactly the label's paper keys
    assert "  - [@p1]\n" in prompt


async def test_human_citation_type_wins_over_llm(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    from paperz.contracts.domain import ClassificationSource

    label, papers = await _setup_label_with_papers(db_session, 2)
    edge = await make_edge(db_session, papers[0], papers[1], types=("supports",))
    from paperz.models.analysis import CitationClassification, CitationType

    type_id = (
        await db_session.execute(select(CitationType.id).where(CitationType.key == "background"))
    ).scalar_one()
    db_session.add(
        CitationClassification(
            citation_id=edge.id, citation_type_id=type_id, source=ClassificationSource.HUMAN
        )
    )
    await db_session.flush()
    run = await make_run(db_session)
    await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "[@p1] -> [@p2]: background, supports" in prompt  # human row adds, llm row stays


async def test_abstract_only_paper_is_sent_with_its_abstract(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    from paperz.contracts.domain import PaperStatus

    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "abs")
    paper = await make_paper(
        db_session,
        "abs1",
        title="Abstract only",
        status=PaperStatus.NEEDS_PDF,
        abstract="Abs text.",
    )
    await add_paper_label(db_session, paper, label, at=FROZEN_NOW)
    run = await make_run(db_session)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state == ReviewBuildState.DONE
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "Labelled from the abstract only" in prompt
    assert "Abs text." in prompt


async def test_paper_without_citation_key_is_excluded_and_logged(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "keys")
    keyed = await make_paper(db_session, "keyed1")
    await make_summary(db_session, keyed)
    await add_paper_label(db_session, keyed, label, at=FROZEN_NOW)
    keyless = await make_paper(db_session, None, title="No key paper")
    await make_summary(db_session, keyless)
    await add_paper_label(db_session, keyless, label, at=FROZEN_NOW)
    run = await make_run(db_session)
    with caplog.at_level(logging.WARNING, logger="paperz.reviews.engine"):
        result = await engine.build_label(
            run.id,
            label.id,
            trigger=ReviewTrigger.NIGHTLY,
            requested_mode=ReviewBuildMode.INCREMENTAL,
        )
    assert result.state == ReviewBuildState.DONE
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "[@keyed1]" in prompt
    assert "No key paper" not in prompt
    assert any("no citation_key" in r.message for r in caplog.records)


# --------------------------------------------------------------------------- key stripping


def test_strip_unknown_citations_groups_and_counts() -> None:
    known = {"a", "b"}
    cleaned, count, keys = strip_unknown_citations(
        "See [@a] and [@nope] and [@a; @nope] and [@x; @y].", known
    )
    assert cleaned == "See [@a] and  and [@a] and ."
    # stripped keys are counted per occurrence: nope (standalone), nope (in the group), x, y
    assert count == 4
    assert keys == ["nope", "x", "y"]


def test_strip_keeps_known_keys_in_groups() -> None:
    cleaned, count, keys = strip_unknown_citations("[@a; @b; @zzz]", {"a", "b"})
    assert cleaned == "[@a; @b]"
    assert count == 1 and keys == ["zzz"]


async def test_llm_result_with_invented_keys_is_stripped_and_counted(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "strip")
    p1 = await make_paper(db_session, "k1")
    p2 = await make_paper(db_session, "k2")  # in the library but NOT in the label
    await make_summary(db_session, p1)
    await make_summary(db_session, p2)
    await add_paper_label(db_session, p1, label, at=FROZEN_NOW)
    llm.responders[LlmTask.REVIEW_UPDATE] = ReviewUpdateOutput(
        content_md="Page citing [@k1], [@k2] and invented [@hallucinated; @k1].",
        change_summary="added",
    )
    run = await make_run(db_session)
    with caplog.at_level(logging.WARNING, logger="paperz.reviews.engine"):
        result = await engine.build_label(
            run.id,
            label.id,
            trigger=ReviewTrigger.NIGHTLY,
            requested_mode=ReviewBuildMode.INCREMENTAL,
        )
    assert result.state == ReviewBuildState.DONE
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    # k2 is in the library, so it survives stripping; only the invented key is stripped from the
    # group (the word "invented" outside the brackets is plain text and stays)
    assert page.content_md == "Page citing [@k1], [@k2] and invented [@k1]."
    assert any("stripped 1 unknown citation key" in r.message for r in caplog.records)


# --------------------------------------------------------------------------- mode resolution


def test_resolve_build_mode_rules() -> None:
    # merge flag forces full
    assert resolve_build_mode(
        requested=ReviewBuildMode.INCREMENTAL,
        needs_full_rebuild=True,
        pending_count=1,
        paper_count=1,
        papers_at_full_build=None,
    ) == (ReviewBuildMode.FULL, False)
    # doubling: >= 2x papers_at_full_build and >= 4 papers
    assert resolve_build_mode(
        requested=ReviewBuildMode.INCREMENTAL,
        needs_full_rebuild=False,
        pending_count=1,
        paper_count=4,
        papers_at_full_build=2,
    ) == (ReviewBuildMode.FULL, True)
    # 3 papers with papers_at_full_build=2: not doubled enough / below 4
    assert resolve_build_mode(
        requested=ReviewBuildMode.INCREMENTAL,
        needs_full_rebuild=False,
        pending_count=1,
        paper_count=3,
        papers_at_full_build=2,
    ) == (ReviewBuildMode.INCREMENTAL, False)
    # more than 20 new papers -> full
    assert resolve_build_mode(
        requested=ReviewBuildMode.INCREMENTAL,
        needs_full_rebuild=False,
        pending_count=REVIEW_CLUSTER_MAX_PAPERS + 1,
        paper_count=100,
        papers_at_full_build=100,
    ) == (ReviewBuildMode.FULL, False)
    assert resolve_build_mode(
        requested=ReviewBuildMode.INCREMENTAL,
        needs_full_rebuild=False,
        pending_count=REVIEW_CLUSTER_MAX_PAPERS,
        paper_count=100,
        papers_at_full_build=100,
    ) == (ReviewBuildMode.INCREMENTAL, False)
    # explicit full stays full
    assert resolve_build_mode(
        requested=ReviewBuildMode.FULL,
        needs_full_rebuild=False,
        pending_count=1,
        paper_count=1,
        papers_at_full_build=None,
    ) == (ReviewBuildMode.FULL, False)


# --------------------------------------------------------------------------- full rebuild


async def test_more_than_20_new_papers_runs_full_rebuild(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, REVIEW_CLUSTER_MAX_PAPERS + 1)
    run = await make_run(db_session)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state == ReviewBuildState.DONE
    assert result.mode == ReviewBuildMode.FULL
    notes_calls = [c for c in llm.calls if c.task == LlmTask.REVIEW_NOTES]
    rebuild_calls = [c for c in llm.calls if c.task == LlmTask.REVIEW_REBUILD]
    # 21 papers -> 2 clusters (20 + 1) -> 2 notes calls + 1 rebuild
    assert len(notes_calls) == 2
    assert len(rebuild_calls) == 1
    assert all(c.label_id == label.id for c in llm.calls)
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.last_full_build_at == FROZEN_NOW
    assert page.papers_at_full_build == REVIEW_CLUSTER_MAX_PAPERS + 1
    assert page.built_through == FROZEN_NOW
    revision = (
        await db_session.execute(
            select(ReviewPageRevision).where(ReviewPageRevision.label_id == label.id)
        )
    ).scalar_one()
    assert revision.trigger == ReviewTrigger.MANUAL  # manual run, not auto_full
    assert result.cost_usd == pytest.approx(3 * llm.cost_per_call)


async def test_auto_full_rebuild_on_doubling(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 4)
    # last full build covered 2 papers; the label now has 4 (>= 2x and >= 4) -> auto full
    await make_page(
        db_session,
        label,
        content_md="# Old page",
        updated_at=FROZEN_NOW - timedelta(days=5),
        built_through=FROZEN_NOW - timedelta(days=5),
        last_full_build_at=FROZEN_NOW - timedelta(days=5),
        papers_at_full_build=2,
    )
    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.mode == ReviewBuildMode.FULL
    assert result.state == ReviewBuildState.DONE
    revision = (
        await db_session.execute(
            select(ReviewPageRevision).where(ReviewPageRevision.label_id == label.id)
        )
    ).scalar_one()
    assert revision.trigger == ReviewTrigger.AUTO_FULL
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.papers_at_full_build == 4
    assert page.last_full_build_at == FROZEN_NOW
    # the current page is passed to the rebuild for continuity of human text
    rebuild_prompt = prompt_texts(llm, LlmTask.REVIEW_REBUILD)[0]
    assert "# Old page" in rebuild_prompt


async def test_needs_full_rebuild_flag_forces_full_and_is_cleared(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 3)
    await make_page(db_session, label, needs_full_rebuild=True)
    run = await make_run(db_session)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.mode == ReviewBuildMode.FULL
    _expire(db_session)
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.needs_full_rebuild is False
    assert page.last_full_build_at == FROZEN_NOW
    # single cluster: still notes + rebuild (documented choice)
    assert len([c for c in llm.calls if c.task == LlmTask.REVIEW_NOTES]) == 1
    assert len([c for c in llm.calls if c.task == LlmTask.REVIEW_REBUILD]) == 1


async def test_full_rebuild_clusters_by_embedding_similarity(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    # 25 papers on e0, 20 on e1, keys zero-padded so the greedy order is p01..p45: cluster 1
    # fills with the first 20 e0 papers, the remaining 5 e0 spill into cluster 2, the 20 e1
    # papers form cluster 3 (cosine 0 is not a positive similarity).
    n = 45
    embeddings = [basis_vector(0) for _ in range(25)] + [basis_vector(1) for _ in range(20)]
    label, papers = await _setup_label_with_papers(db_session, n, embeddings=embeddings, pad=2)
    # one embedding-less paper citing p01 (whose cluster is full) -> smallest cluster with room
    extra = await make_paper(db_session, "extra", title="Extra", embedding=None)
    await make_summary(db_session, extra)
    await add_paper_label(db_session, extra, label, at=FROZEN_NOW)
    await make_edge(db_session, extra, papers[0], types=("supports",))
    # another embedding-less paper citing p21 (its cluster fills up early because the edge
    # raises p21's degree) -> falls back to the smallest cluster with room
    extra2 = await make_paper(db_session, "extra2", title="Extra2", embedding=None)
    await make_summary(db_session, extra2)
    await add_paper_label(db_session, extra2, label, at=FROZEN_NOW)
    await make_edge(db_session, extra2, papers[20], types=("supports",))

    run = await make_run(db_session)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.MANUAL, requested_mode=ReviewBuildMode.FULL
    )
    assert result.mode == ReviewBuildMode.FULL and result.state == ReviewBuildState.DONE
    notes_calls = [c for c in llm.calls if c.task == LlmTask.REVIEW_NOTES]
    assert len(notes_calls) == 3
    assert len([c for c in llm.calls if c.task == LlmTask.REVIEW_REBUILD]) == 1

    def cluster_keys(call: LlmCall) -> set[str]:
        user = next(m["content"] for m in call.messages if m["role"] == "user")
        return {
            line.split("]")[0].removeprefix("### [@")
            for line in user.splitlines()
            if line.startswith("### [@")
        }

    clusters = [cluster_keys(c) for c in notes_calls]
    sizes = sorted(len(c) for c in clusters)
    # 20 e0 fill cluster 1; the remaining 5 e0 + both embedding-less papers form the small
    # cluster; the 20 e1 papers form the third
    assert sizes == [7, 20, 20]
    assert all(len(c) <= REVIEW_CLUSTER_MAX_PAPERS for c in clusters)
    by_key = {k: i for i, c in enumerate(clusters) for k in c}
    # both embedding-less papers land in the small cluster (the neighbour's cluster when it has
    # room, else the smallest cluster with room)
    assert by_key["extra"] == by_key["extra2"] == by_key["p20"]
    assert by_key["p01"] != by_key["p20"]  # orthogonal groups never mix


def test_cluster_papers_greedy_similarity_and_max_size() -> None:
    papers = [
        ClusterPaper(paper_id=UUID(int=i), citation_key=f"k{i}", embedding=basis_vector(i % 3))
        for i in range(45)
    ]
    clusters = cluster_papers(papers, [], max_size=20)
    # 3 orthogonal groups -> 3 clusters of 15 each (cosine 0 is not > 0, so no cross-joining)
    assert [len(c) for c in clusters] == [15, 15, 15]
    # similar papers cluster together
    similar = [
        ClusterPaper(paper_id=UUID(int=1), citation_key="a", embedding=basis_vector(0)),
        ClusterPaper(paper_id=UUID(int=2), citation_key="b", embedding=mixed_vector(0, 1)),
    ]
    clusters = cluster_papers(similar, [])
    assert len(clusters) == 1 and len(clusters[0]) == 2  # cosine 1/sqrt(2) > 0
    # orthogonal -> separate clusters
    ortho = [
        ClusterPaper(paper_id=UUID(int=1), citation_key="a", embedding=basis_vector(0)),
        ClusterPaper(paper_id=UUID(int=2), citation_key="b", embedding=basis_vector(5)),
    ]
    assert len(cluster_papers(ortho, [])) == 2
    # max size: 21 identical -> 20 + 1
    many = [
        ClusterPaper(paper_id=UUID(int=i), citation_key=f"k{i}", embedding=basis_vector(0))
        for i in range(21)
    ]
    clusters = cluster_papers(many, [], max_size=20)
    assert sorted(len(c) for c in clusters) == [1, 20]


def test_cluster_papers_embedding_less_goes_to_most_cited_neighbour() -> None:
    import uuid

    a = ClusterPaper(paper_id=uuid.UUID(int=1), citation_key="a", embedding=basis_vector(0))
    b = ClusterPaper(paper_id=uuid.UUID(int=2), citation_key="b", embedding=basis_vector(1))
    keyless = ClusterPaper(paper_id=uuid.UUID(int=3), citation_key="keyless", embedding=None)
    # keyless cites a (a is the most-cited in-label neighbour of keyless)
    clusters = cluster_papers([a, b, keyless], [(keyless.paper_id, a.paper_id)])
    assert len(clusters) == 2
    assert keyless in clusters[0] and a in clusters[0]
    # without edges -> smallest cluster
    clusters = cluster_papers([a, b, keyless], [])
    assert keyless in clusters[0]  # clusters[0] is the smallest (1 member)


# --------------------------------------------------------------------------- the human-edit race


async def test_human_save_during_build_discards_the_llm_result(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    clock: Clock,
    publisher: RecordingPublisher,
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 2)
    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    plan = await engine.plan_build(
        label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert plan is not None and plan.fingerprint == (None, 0)
    outputs = await engine.run_llm(plan)
    assert outputs is not None
    # a human saves the page while the build is running
    saved = await service.save_page(
        db_session,
        label_id=label.id,
        content_md="# Human edit",
        base_updated_at=None,
        user_id=await make_user(db_session),
        now=clock.now,
    )
    assert saved is not None
    result = await engine.apply_build(run.id, plan, outputs)
    assert result.state == ReviewBuildState.SKIPPED
    assert result.revision_id is None
    _expire(db_session)
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.content_md == "# Human edit"  # the human edit survives
    assert page.updated_by_llm is False
    assert page.built_through is None  # the label stays pending
    assert (await pending_labels(db_session)) != []
    revisions = (await db_session.execute(select(ReviewPageRevision))).scalars().all()
    assert len(revisions) == 1  # only the human revision; the LLM result was not written
    assert revisions[0].author == ReviewAuthor.USER
    skipped = [
        e
        for e in publisher.events
        if isinstance(e, ReviewBuildChanged) and e.state == ReviewBuildState.SKIPPED
    ]
    assert len(skipped) == 1 and skipped[0].label_id == label.id
    # no ReviewPageUpdated for the discarded LLM result
    assert not [e for e in publisher.events if isinstance(e, ReviewPageUpdated)]


async def test_human_save_before_build_is_seen_by_the_plan(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient, clock: Clock
) -> None:
    """A page that already has a human revision: the build integrates into it (current page in
    the prompt) and overwrites it on save (last write wins for builds after their plan)."""
    label, _papers = await _setup_label_with_papers(db_session, 1)
    await service.save_page(
        db_session,
        label_id=label.id,
        content_md="# Human notes",
        base_updated_at=None,
        user_id=await make_user(db_session),
        now=clock.now,
    )
    run = await make_run(db_session)
    result = await engine.build_label(
        run.id, label.id, trigger=ReviewTrigger.NIGHTLY, requested_mode=ReviewBuildMode.INCREMENTAL
    )
    assert result.state == ReviewBuildState.DONE
    prompt = prompt_texts(llm, LlmTask.REVIEW_UPDATE)[0]
    assert "# Human notes" in prompt  # current page passed through
    page = await db_session.get(ReviewPage, label.id)
    assert page is not None
    assert page.content_md == "# Review\n\nUpdated by the librarian."
    revisions = (
        (
            await db_session.execute(
                select(ReviewPageRevision).order_by(ReviewPageRevision.created_at)
            )
        )
        .scalars()
        .all()
    )
    assert [r.author for r in revisions] == [ReviewAuthor.USER, ReviewAuthor.LLM]


# --------------------------------------------------------------------------- runs


async def test_nightly_run_bookkeeping_cost_and_events(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    publisher: RecordingPublisher,
    clock: Clock,
) -> None:
    _label_a, _papers = await _setup_label_with_papers(db_session, 1)
    pool2 = await make_pool(db_session, "Pool2")
    label_b = await make_label(db_session, pool2, "second")
    p = await make_paper(db_session, "pb")
    await make_summary(db_session, p)
    await add_paper_label(db_session, p, label_b, at=FROZEN_NOW)

    # start the nightly run through the tick (schedule set to due below)
    from sqlalchemy import update

    from paperz.contracts.domain import SettingKey
    from paperz.models.ops import Setting

    await db_session.execute(
        update(Setting)
        .where(Setting.key == SettingKey.REVIEWS_SCHEDULE)
        .values(value={"enabled": True, "hour": 0, "timezone": "UTC"})
    )
    run_id = await engine.maybe_start_nightly()
    assert run_id is not None
    _expire(db_session)
    run = await db_session.get(ReviewBuildRun, run_id)
    assert run is not None
    assert run.trigger == ReviewTrigger.NIGHTLY
    assert run.labels_built == 2
    assert run.labels_failed == 0
    assert run.finished_at == FROZEN_NOW
    assert run.error is None
    assert float(run.cost_usd or 0) == pytest.approx(2 * llm.cost_per_call)
    states = [
        e.state
        for e in publisher.events
        if isinstance(e, ReviewBuildChanged) and e.label_id is None
    ]
    assert ReviewBuildState.RUNNING in states and ReviewBuildState.DONE in states
    # both labels are no longer pending
    assert await pending_labels(db_session) == []


async def test_llm_unavailable_stops_the_run_and_labels_stay_pending(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    publisher: RecordingPublisher,
    clock: Clock,
) -> None:
    label_a, _papers = await _setup_label_with_papers(db_session, 1)
    _label_b, _papers2 = await _setup_label_with_papers(
        db_session, 1, pool_name="Topics2", prefix="q"
    )  # other label
    llm.unavailable = 1  # the first call raises LlmUnavailable
    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    run_id = run.id
    await engine.run_nightly(run_id)
    _expire(db_session)
    run_row = await db_session.get(ReviewBuildRun, run_id)
    assert run_row is not None
    assert run_row.labels_built == 0
    assert run_row.error is not None and "LlmUnavailable" in run_row.error
    assert run_row.finished_at == FROZEN_NOW
    assert await pending_labels(db_session)  # both labels still pending
    assert await db_session.get(ReviewPage, label_a.id) is None  # nothing written
    failed = [
        e for e in publisher.events if isinstance(e, ReviewBuildChanged) and e.label_id is None
    ]
    assert failed[-1].state == ReviewBuildState.FAILED


async def test_permanent_llm_error_fails_one_label_and_the_run_continues(
    db_session: AsyncSession,
    engine: ReviewEngine,
    llm: FakeLlmClient,
    publisher: RecordingPublisher,
) -> None:
    pool = await make_pool(db_session)
    bad = await make_label(db_session, pool, "BadLabel")
    good = await make_label(db_session, pool, "GoodLabel")
    for label in (bad, good):
        p = await make_paper(db_session, f"p-{label.name}", title=label.name)
        await make_summary(db_session, p)
        await add_paper_label(db_session, p, label, at=FROZEN_NOW)

    def responder(messages: Sequence[LlmMessage], output_model: type[BaseModel]) -> BaseModel:
        text = "\n".join(m["content"] for m in messages)
        if "BadLabel" in text:
            raise LlmError("output failed validation twice")
        return ReviewUpdateOutput(content_md="# Good page", change_summary="ok")

    llm.responders[LlmTask.REVIEW_UPDATE] = responder
    run = await make_run(db_session, ReviewTrigger.NIGHTLY)
    run_id = run.id
    await engine.run_nightly(run_id)
    _expire(db_session)
    run_row = await db_session.get(ReviewBuildRun, run_id)
    assert run_row is not None
    assert run_row.labels_built == 1 and run_row.labels_failed == 1
    assert run_row.error is None  # the run itself completed
    assert await db_session.get(ReviewPage, good.id) is not None
    assert await db_session.get(ReviewPage, bad.id) is None
    failed = [
        e
        for e in publisher.events
        if isinstance(e, ReviewBuildChanged)
        and e.label_id == bad.id
        and e.state == ReviewBuildState.FAILED
    ]
    assert len(failed) == 1
    # the failed label stays pending
    assert {lbl.id for lbl in await pending_labels(db_session)} == {bad.id}


async def test_manual_rebuild_request_creates_run_and_defers_job(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient, clock: Clock
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 2)
    deferrer = FakeDeferrer()
    # the API route: create + commit the run row first, then defer the job
    response = await service.request_rebuild(
        db_session, label_id=label.id, mode=ReviewBuildMode.FULL, now=clock.now
    )
    assert response is not None and response.run_id is not None
    assert response.estimate_only is False and response.mode == ReviewBuildMode.FULL
    run_id = response.run_id  # capture before commit (the test session expires on commit)
    label_id = label.id
    await db_session.commit()
    await deferrer.defer_review_build(run_id=run_id, label_id=label_id, mode=ReviewBuildMode.FULL)
    assert deferrer.calls == [(run_id, label_id, ReviewBuildMode.FULL)]
    run = await db_session.get(ReviewBuildRun, run_id)
    assert run is not None and run.trigger == ReviewTrigger.MANUAL
    # the worker picks the job up:
    await engine.run_manual_run(run_id, label_id, ReviewBuildMode.FULL)
    _expire(db_session)
    run_row = await db_session.get(ReviewBuildRun, run_id)
    assert run_row is not None
    assert run_row.labels_built == 1 and run_row.finished_at == FROZEN_NOW
    page = await db_session.get(ReviewPage, label_id)
    assert page is not None
    assert page.last_full_build_at == FROZEN_NOW
    assert len([c for c in llm.calls if c.task == LlmTask.REVIEW_NOTES]) == 1
    assert len([c for c in llm.calls if c.task == LlmTask.REVIEW_REBUILD]) == 1


async def test_run_manual_run_recreates_a_lost_run_row(
    db_session: AsyncSession, engine: ReviewEngine, llm: FakeLlmClient
) -> None:
    """If the API's transaction lost the race after deferring, the worker's task re-creates the
    run row with the given id."""
    label, _papers = await _setup_label_with_papers(db_session, 1)
    run_id = UUID(int=1234)
    await engine.run_manual_run(run_id, label.id, ReviewBuildMode.INCREMENTAL)
    _expire(db_session)
    run = await db_session.get(ReviewBuildRun, run_id)
    assert run is not None
    assert run is not None and run.trigger == ReviewTrigger.MANUAL and run.labels_built == 1


# --------------------------------------------------------------------------- estimates


async def test_estimate_incremental_renders_one_call_and_prices_it(
    db_session: AsyncSession,
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, 3)
    response = await estimate_rebuild(
        db_session,
        review_prompts(),
        label.id,
        ReviewBuildMode.INCREMENTAL,
        models={},
        prices={},
    )
    assert response is not None
    assert response.estimate_only is True
    assert response.mode == ReviewBuildMode.INCREMENTAL
    assert response.papers == 3  # pending papers (no page yet -> all)
    assert response.estimated_calls == 1
    assert response.estimated_cost_usd is not None
    assert response.estimated_cost_usd > 0
    assert "rendered" in (response.basis or "")
    assert response.run_id is None


async def test_estimate_full_counts_clusters_plus_rebuild(
    db_session: AsyncSession,
) -> None:
    embeddings = [basis_vector(0) for _ in range(25)] + [basis_vector(1) for _ in range(20)]
    label, _papers = await _setup_label_with_papers(db_session, 45, embeddings=embeddings)
    response = await estimate_rebuild(
        db_session, review_prompts(), label.id, ReviewBuildMode.FULL, models={}, prices={}
    )
    assert response is not None and response.mode == ReviewBuildMode.FULL
    assert response.papers == 45
    assert response.estimated_calls == 4  # 3 clusters + 1 rebuild
    assert response.estimated_cost_usd is not None and response.estimated_cost_usd > 0


async def test_estimate_unknown_label_is_none(db_session: AsyncSession) -> None:
    assert (
        await estimate_rebuild(
            db_session,
            review_prompts(),
            UUID(int=999),
            ReviewBuildMode.INCREMENTAL,
            models={},
            prices={},
        )
        is None
    )


async def test_estimate_incremental_upgrades_to_full_when_too_many_pending(
    db_session: AsyncSession,
) -> None:
    label, _papers = await _setup_label_with_papers(db_session, REVIEW_CLUSTER_MAX_PAPERS + 1)
    response = await estimate_rebuild(
        db_session, review_prompts(), label.id, ReviewBuildMode.INCREMENTAL, models={}, prices={}
    )
    assert response is not None and response.mode == ReviewBuildMode.FULL
    assert response.estimated_calls == 3  # 2 clusters + rebuild
