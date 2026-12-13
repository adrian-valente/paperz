"""The search engine — each ranked list alone, RRF fusion order, filters (each and combined),
scope, grouping and the passage cap, snippet segments, prefix match, annotation hits, and the
HNSW post-filter case.

Vectors are unit vectors, so cosine similarities (and therefore the vector-list ranks) are exact;
the query embedding comes from :class:`~tests.test_search_support.StaticEmbedLlm`.
"""

import uuid
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.domain import ClassificationSource, PaperStatus
from paperz.contracts.labels import PaperLabelSource
from paperz.contracts.search import (
    MAX_PASSAGES_PER_PAPER,
    RRF_K,
    PassageKind,
    SearchMatch,
    SearchMode,
    SearchScope,
)
from paperz.models.labels import PaperLabel
from paperz.schemas.search import SearchResponse
from paperz.search.engine import (
    SearchParams,
    _annotation_fts,
    _chunk_fts,
    _chunk_vectors,
    _paper_fts,
    _paper_vectors,
    run_search,
)
from paperz.search.query import parse_tsquery
from paperz.search.scope import paper_predicate
from tests.test_search_support import (
    StaticEmbedLlm,
    add_author,
    assign_label,
    classify_citation,
    classify_paper,
    make_annotation,
    make_artifact,
    make_chunk,
    make_citation,
    make_citation_type,
    make_label,
    make_paper,
    make_paper_type,
    make_pool,
    make_user,
    refresh_chunk_tsv,
    unit,
)

pytestmark = pytest.mark.db

ATTENTION_CHUNK = (
    "The dominant sequence transduction models are based on complex recurrent neural networks "
    "that attend over the input sequence."
)
MULTIHEAD_CHUNK = (
    "Multi-head attention allows the model to jointly attend to information from different "
    "representation subspaces at different positions."
)
GRAPH_CHUNK = "We present message passing neural networks for structured data."
TIMESERIES_CHUNK = "Attention mechanisms let the model focus on relevant time steps."


async def seed(db: AsyncSession, *, with_chunk_embeddings: bool = True) -> SimpleNamespace:
    """A small library: three ready papers (p1 attention, p2 graph, p3 time series) plus one
    out-of-library stub, chunks on each paper, one annotation on p1, citations p2->p1, p3->p1."""
    user = await make_user(db)
    p1 = await make_paper(
        db,
        title="Attention is all you need",
        abstract="We propose the Transformer, a paper about a model relying on attention.",
        year=2017,
        embedding=unit(0),
    )
    await add_author(db, p1, "Ashish Vaswani")
    p2 = await make_paper(
        db,
        title="Graph neural networks",
        abstract="We present a paper about a model for structured data.",
        year=2019,
        embedding=unit(1),
    )
    p3 = await make_paper(
        db,
        title="Time series transformers",
        abstract="We apply attention in a paper about time series forecasting.",
        year=2021,
        embedding=None,
    )
    stub = await make_paper(
        db,
        title="A reference",
        abstract="A paper about an out-of-library topic.",
        year=2018,
        status=PaperStatus.UNPROCESSED,
        in_library=False,
    )

    def chunk_emb(axis: int) -> list[float] | None:
        return unit(axis) if with_chunk_embeddings else None

    c1 = await make_chunk(
        db, p1, text=ATTENTION_CHUNK, ordinal=0, page_from=1, page_to=2, embedding=chunk_emb(0)
    )
    c4 = await make_chunk(
        db, p1, text=MULTIHEAD_CHUNK, ordinal=1, page_from=6, page_to=7, embedding=chunk_emb(3)
    )
    c2 = await make_chunk(
        db, p2, text=GRAPH_CHUNK, ordinal=0, page_from=3, page_to=4, embedding=chunk_emb(1)
    )
    c3 = await make_chunk(
        db, p3, text=TIMESERIES_CHUNK, ordinal=0, page_from=5, page_to=5, embedding=chunk_emb(2)
    )
    for paper in (p1, p2, p3):
        await refresh_chunk_tsv(db, paper.id)
    artifact = await make_artifact(db, p1)
    annotation = await make_annotation(
        db,
        p1,
        artifact,
        user,
        page=9,
        quote="jointly attend to information from different subspaces",
        note_md="key mechanism of the paper",
        color=AnnotationColor.BLUE,
    )
    edge21 = await make_citation(db, p2, p1)
    edge31 = await make_citation(db, p3, p1)
    return SimpleNamespace(
        user=user,
        p1=p1,
        p2=p2,
        p3=p3,
        stub=stub,
        c1=c1,
        c2=c2,
        c3=c3,
        c4=c4,
        artifact=artifact,
        annotation=annotation,
        edge21=edge21,
        edge31=edge31,
    )


def params(q: str, **kwargs: Any) -> SearchParams:
    return SearchParams(q=q, **kwargs)


async def search(
    db: AsyncSession, q: str, llm: StaticEmbedLlm | None = None, **kwargs: Any
) -> SearchResponse:
    return await run_search(db, llm=llm or StaticEmbedLlm(), params=params(q, **kwargs))


def result_ids(response: SearchResponse) -> list[UUID]:
    return [result.paper.id for result in response.results]


# --------------------------------------------------------------------------- each list alone
# ---------------------------------------------------------------------------


async def test_paper_fts_list_alone(db_session: AsyncSession) -> None:
    s = await seed(db_session, with_chunk_embeddings=False)
    pred = await paper_predicate(db_session, params("attention"))
    tsq = await parse_tsquery(db_session, "attention")
    assert tsq is not None
    rows = await _paper_fts(db_session, pred, tsq)
    # p1 matches on the title (weight A) and abstract; p3 only on the abstract (C) — p1 first.
    assert [row[0] for row in rows] == [s.p1.id, s.p3.id]
    assert rows[0][1] > rows[1][1]


async def test_chunk_fts_list_alone(db_session: AsyncSession) -> None:
    s = await seed(db_session, with_chunk_embeddings=False)
    pred = await paper_predicate(db_session, params("transduction"))
    tsq = await parse_tsquery(db_session, "transduction")
    assert tsq is not None
    rows = await _chunk_fts(db_session, pred, tsq)
    assert [row.chunk_id for row in rows] == [s.c1.id]
    assert rows[0].paper_id == s.p1.id
    assert (rows[0].page_from, rows[0].page_to) == (1, 2)


async def test_annotation_fts_list_alone(db_session: AsyncSession) -> None:
    s = await seed(db_session, with_chunk_embeddings=False)
    pred = await paper_predicate(db_session, params("mechanism"))
    tsq = await parse_tsquery(db_session, "mechanism")
    assert tsq is not None
    rows = await _annotation_fts(db_session, pred, tsq)
    assert [row.annotation_id for row in rows] == [s.annotation.id]
    assert rows[0].paper_id == s.p1.id and rows[0].page == 9


async def test_paper_vector_list_alone(db_session: AsyncSession) -> None:
    s = await seed(db_session, with_chunk_embeddings=False)
    pred = await paper_predicate(db_session, params("anything"))
    rows = await _paper_vectors(db_session, pred, unit(1))
    # p2 (unit 1, distance 0) first, then p1 (unit 0, distance 1); p3 has no embedding.
    assert [row[0] for row in rows] == [s.p2.id, s.p1.id]
    assert rows[0][1] == pytest.approx(1.0)
    assert rows[1][1] == pytest.approx(0.0)


async def test_chunk_vector_list_alone(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    pred = await paper_predicate(db_session, params("anything"))
    rows = await _chunk_vectors(db_session, pred, unit(2))
    assert next(row.chunk_id for row in rows) == s.c3.id
    assert rows[0].paper_id == s.p3.id


# ------------------------------------------------------- fusion, grouping, snippets
# ---------------------------------------------------------------------------


async def test_hybrid_fusion_order(db_session: AsyncSession) -> None:
    """RRF at the paper level: a paper matched by both families outranks one matched by a single
    list, and the exact fused scores follow ``1 / (RRF_K + rank)``."""
    s = await seed(db_session, with_chunk_embeddings=False)
    # q="graph" matches only p2's paper full text (rank 1); the query vector unit(1) ranks p2
    # first and p1 second among paper vectors. Chunks carry no embeddings here.
    response = await search(db_session, "graph", StaticEmbedLlm(unit(1)), mode=SearchMode.HYBRID)
    assert result_ids(response) == [s.p2.id, s.p1.id]
    by_id = {result.paper.id: result for result in response.results}
    assert by_id[s.p2.id].score == pytest.approx(1 / (RRF_K + 1) + 1 / (RRF_K + 1))
    assert by_id[s.p1.id].score == pytest.approx(1 / (RRF_K + 2))
    assert by_id[s.p2.id].matched_by == [SearchMatch.FULLTEXT, SearchMatch.SEMANTIC]
    assert by_id[s.p1.id].matched_by == [SearchMatch.SEMANTIC]
    assert response.mode_used is SearchMode.HYBRID and response.degraded is None


async def test_fulltext_result_groups_passages_with_snippet_segments(
    db_session: AsyncSession,
) -> None:
    s = await seed(db_session)
    response = await search(db_session, "attention", mode=SearchMode.FULLTEXT)
    assert set(result_ids(response)) == {s.p1.id, s.p3.id}
    p1_result = next(r for r in response.results if r.paper.id == s.p1.id)
    assert p1_result.matched_by == [SearchMatch.FULLTEXT]
    # p1's matching chunks are passages with page ranges and a highlighted snippet.
    chunk_passages = [p for p in p1_result.passages if p.kind is PassageKind.CHUNK]
    # c4 is p1's only chunk containing the lexeme "attention" ("attend" in c1 is a different
    # lexeme and does not prefix-match "attention:*").
    assert {p.chunk_id for p in chunk_passages} == {s.c4.id}
    passage = next(p for p in chunk_passages if p.chunk_id == s.c4.id)
    assert (passage.page_from, passage.page_to) == (6, 7)
    assert any(seg.match and "attention" in seg.text for seg in passage.snippet)
    joined = "".join(seg.text for seg in passage.snippet)
    # The headline window is around the match, inside the chunk text.
    assert "attention" in joined and "jointly attend" in joined
    # No headline marker or control character survives into the segments.
    for seg in passage.snippet:
        assert "\ue000" not in seg.text and "\ue001" not in seg.text
        assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in seg.text)


async def test_annotation_hit_is_a_passage_with_author_and_color(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    response = await search(db_session, "mechanism", mode=SearchMode.FULLTEXT)
    # "mechanisms" in p3's chunk also prefix-matches, so both papers match; the annotation is on p1.
    assert s.p1.id in result_ids(response)
    p1_result = next(r for r in response.results if r.paper.id == s.p1.id)
    passage = p1_result.passages[0]
    assert passage.kind is PassageKind.ANNOTATION
    assert passage.annotation_id == s.annotation.id
    assert (passage.page_from, passage.page_to) == (9, 9)
    assert passage.author is not None and passage.author.name == s.user.name
    assert passage.color is AnnotationColor.BLUE
    assert any(seg.match and "mechanism" in seg.text for seg in passage.snippet)


async def test_prefix_match_finds_a_partial_last_term(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    response = await search(db_session, "transduct", mode=SearchMode.FULLTEXT)
    assert s.p1.id in result_ids(response)
    passage = next(p for r in response.results if r.paper.id == s.p1.id for p in r.passages)
    assert passage.chunk_id == s.c1.id


async def test_semantic_search_uses_vectors_only_and_prefix_snippets(
    db_session: AsyncSession,
) -> None:
    s = await seed(db_session)
    response = await search(
        db_session, "anything", StaticEmbedLlm(unit(0)), mode=SearchMode.SEMANTIC
    )
    # qvec unit(0): paper vector rank 1 is p1, chunk vector rank 1 is c1 — p1 tops the fusion.
    assert result_ids(response)[0] == s.p1.id
    result = response.results[0]
    assert result.matched_by == [SearchMatch.SEMANTIC]
    assert result.score == pytest.approx(2 / (RRF_K + 1))
    passage = result.passages[0]
    assert passage.kind is PassageKind.CHUNK and passage.chunk_id == s.c1.id
    # Vector-only hit: the passage start, no match segments.
    assert all(not seg.match for seg in passage.snippet)
    assert passage.snippet[0].text.startswith("The dominant sequence transduction")


async def test_passage_cap_and_ordering(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    # Five chunks of p1 all containing "attention".
    for i in range(5):
        await make_chunk(
            db_session,
            s.p1,
            text=f"Passage {i} about attention and its role in models.",
            ordinal=10 + i,
            page_from=20 + i,
            page_to=20 + i,
        )
    await refresh_chunk_tsv(db_session, s.p1.id)
    response = await search(db_session, "attention", mode=SearchMode.FULLTEXT)
    p1_result = next(r for r in response.results if r.paper.id == s.p1.id)
    assert len(p1_result.passages) == MAX_PASSAGES_PER_PAPER
    assert all(p.kind is PassageKind.CHUNK for p in p1_result.passages)
    assert len({p.chunk_id for p in p1_result.passages}) == MAX_PASSAGES_PER_PAPER
    # Best first: every passage comes from the chunk full-text list, so the passage order is
    # that list's rank order (restricted to p1).
    tsq = await parse_tsquery(db_session, "attention")
    assert tsq is not None
    pred = await paper_predicate(db_session, params("attention"))
    ranked = [
        row.chunk_id for row in await _chunk_fts(db_session, pred, tsq) if row.paper_id == s.p1.id
    ]
    assert [p.chunk_id for p in p1_result.passages] == ranked[:MAX_PASSAGES_PER_PAPER]


async def test_odd_query_returns_empty_results_not_an_error(db_session: AsyncSession) -> None:
    await seed(db_session)
    for q in ['"', "&|!", "the"]:
        response = await search(db_session, q, mode=SearchMode.FULLTEXT)
        assert response.results == [] and response.total == 0
        assert response.mode_used is SearchMode.FULLTEXT


async def test_pagination_total_limit_offset(db_session: AsyncSession) -> None:
    for i in range(25):
        await make_paper(
            db_session,
            title=f"Paper number {i}",
            abstract="A paper about attention in models.",
            year=2000 + i,
        )
    first = await search(db_session, "attention", mode=SearchMode.FULLTEXT, limit=10, offset=0)
    assert len(first.results) == 10 and first.total == 25 and first.limit == 10
    second = await search(db_session, "attention", mode=SearchMode.FULLTEXT, limit=10, offset=20)
    assert len(second.results) == 5 and second.total == 25 and second.offset == 20
    ids_first = {r.paper.id for r in first.results}
    ids_second = {r.paper.id for r in second.results}
    assert not ids_first & ids_second


# --------------------------------------------------------------------------- scope and filters
# ---------------------------------------------------------------------------


async def test_search_is_library_only_in_every_scope(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    # "paper" appears in every abstract, the reference's included — but references never match,
    # whatever the scope parameter says (sprint 6, library model).
    library = await search(db_session, "paper", mode=SearchMode.FULLTEXT, scope=SearchScope.LIBRARY)
    assert set(result_ids(library)) == {s.p1.id, s.p2.id, s.p3.id}
    everything = await search(db_session, "paper", mode=SearchMode.FULLTEXT, scope=SearchScope.ALL)
    assert set(result_ids(everything)) == {s.p1.id, s.p2.id, s.p3.id}
    assert s.stub.id not in set(result_ids(everything))


async def test_type_filter_uses_the_effective_primary_type(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    method = await make_paper_type(db_session, "method")
    review = await make_paper_type(db_session, "review")
    await classify_paper(db_session, s.p1, method, source=ClassificationSource.LLM)
    # p2: LLM says method, the human override says review — the human row wins.
    await classify_paper(db_session, s.p2, method, source=ClassificationSource.LLM)
    await classify_paper(db_session, s.p2, review, source=ClassificationSource.HUMAN)
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, type="method")
    assert result_ids(response) == [s.p1.id]
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, type="review")
    assert result_ids(response) == [s.p2.id]


async def test_label_and_pool_filters(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    pool = await make_pool(db_session)
    other_pool = await make_pool(db_session, "Other")
    l1 = await make_label(db_session, pool, "Transformers")
    l2 = await make_label(db_session, pool, "Graphs")
    l3 = await make_label(db_session, pool, "Merged away")
    l_other = await make_label(db_session, other_pool, "Elsewhere")
    await assign_label(db_session, s.p1, l1)
    await assign_label(db_session, s.p2, l2)
    # A label merged into l1 counts for l1 (effective-label rule).
    l3.merged_into = l1.id
    await assign_label(db_session, s.p3, l3)
    await assign_label(db_session, s.p1, l_other)
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, label_id=l1.id)
    assert set(result_ids(response)) == {s.p1.id, s.p3.id}
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, pool_id=pool.id)
    assert set(result_ids(response)) == {s.p1.id, s.p2.id, s.p3.id}
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, pool_id=other_pool.id)
    assert result_ids(response) == [s.p1.id]


async def test_rejected_label_does_not_match(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    pool = await make_pool(db_session)
    l1 = await make_label(db_session, pool, "Transformers")
    await assign_label(db_session, s.p1, l1)  # llm row
    # A human removal (rejected row) hides the label.
    db_session.add(
        PaperLabel(
            id=uuid.uuid4(),
            paper_id=s.p1.id,
            label_id=l1.id,
            source=PaperLabelSource.HUMAN,
            rejected=True,
        )
    )
    await db_session.flush()
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, label_id=l1.id)
    assert result_ids(response) == []


async def test_year_range_and_status_filters(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, year_from=2019)
    assert set(result_ids(response)) == {s.p2.id, s.p3.id}
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, year_to=2019)
    assert set(result_ids(response)) == {s.p1.id, s.p2.id}  # the stub (2018) is library-hidden
    response = await search(
        db_session, "paper", mode=SearchMode.FULLTEXT, year_to=2019, scope=SearchScope.ALL
    )
    # scope=all is library-only too: the reference (2018) never matches
    assert set(result_ids(response)) == {s.p1.id, s.p2.id}
    response = await search(
        db_session, "paper", mode=SearchMode.FULLTEXT, year_from=2019, year_to=2019
    )
    assert result_ids(response) == [s.p2.id]
    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, status=PaperStatus.READY)
    assert set(result_ids(response)) == {s.p1.id, s.p2.id, s.p3.id}
    # The reference is unprocessed — but hidden in every scope now (search is library-only).
    response = await search(
        db_session, "paper", mode=SearchMode.FULLTEXT, status=PaperStatus.QUEUED
    )
    assert result_ids(response) == []
    response = await search(
        db_session,
        "paper",
        mode=SearchMode.FULLTEXT,
        status=PaperStatus.UNPROCESSED,
        scope=SearchScope.ALL,
    )
    assert result_ids(response) == []


async def test_cites_and_citation_type_filters(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    uses_data = await make_citation_type(db_session, "uses_data")
    uses_method = await make_citation_type(db_session, "uses_method")
    builds_on = await make_citation_type(db_session, "builds_on")
    # p3 -> p1 uses_data (llm); p2 -> p1 has an llm uses_method plus a human builds_on —
    # the human classification wins, so uses_method is not effective on that edge.
    await classify_citation(db_session, s.edge31, uses_data, source=ClassificationSource.LLM)
    await classify_citation(db_session, s.edge21, uses_method, source=ClassificationSource.LLM)
    await classify_citation(db_session, s.edge21, builds_on, source=ClassificationSource.HUMAN)

    response = await search(db_session, "paper", mode=SearchMode.FULLTEXT, cites=s.p1.id)
    assert set(result_ids(response)) == {s.p2.id, s.p3.id}
    response = await search(
        db_session, "paper", mode=SearchMode.FULLTEXT, cites=s.p1.id, citation_type="uses_data"
    )
    assert result_ids(response) == [s.p3.id]
    response = await search(
        db_session, "paper", mode=SearchMode.FULLTEXT, cites=s.p1.id, citation_type="builds_on"
    )
    assert result_ids(response) == [s.p2.id]


async def test_combined_filters(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    pool = await make_pool(db_session)
    l1 = await make_label(db_session, pool, "Transformers")
    await assign_label(db_session, s.p1, l1)
    await assign_label(db_session, s.p3, l1)
    uses_data = await make_citation_type(db_session, "uses_data")
    await classify_citation(db_session, s.edge31, uses_data, source=ClassificationSource.LLM)
    response = await search(
        db_session,
        "paper",
        mode=SearchMode.FULLTEXT,
        label_id=l1.id,
        year_from=2019,
        cites=s.p1.id,
        citation_type="uses_data",
    )
    assert result_ids(response) == [s.p3.id]


async def test_filters_apply_before_ranking_not_after_fusion(db_session: AsyncSession) -> None:
    """A filter never empties the page after fusion: with a selective filter the ranked lists
    still return the filtered papers (here: the vector list under a label filter — the HNSW
    post-filter case)."""
    pool = await make_pool(db_session)
    label = await make_label(db_session, pool, "Near")
    # 60 papers, most with embeddings far from the query vector; the three labelled ones near.
    near_ids: list[UUID] = []
    for i in range(60):
        paper = await make_paper(
            db_session,
            title=f"Filler paper {i}",
            abstract="A paper about filler content.",
            year=2000,
            embedding=unit(500 + i),
        )
        if i in (0, 10, 20):
            await assign_label(db_session, paper, label)
            near_ids.append(paper.id)
    for i, axis in enumerate((0, 1, 2)):
        paper = await make_paper(
            db_session,
            title=f"Near paper {i}",
            abstract="A paper about attention in models.",
            year=2001,
            embedding=unit(axis),
        )
        await assign_label(db_session, paper, label)
        near_ids.append(paper.id)
    response = await search(
        db_session,
        "attention",
        StaticEmbedLlm(unit(0)),
        mode=SearchMode.SEMANTIC,
        label_id=label.id,
    )
    # All six labelled papers are found despite the selective post-filter on the HNSW scan
    # (6 of 63 papers match; the enlarged ef_search keeps the index scan from returning too
    # few), and the closest one (unit(0), distance 0) ranks first.
    assert set(result_ids(response)) == set(near_ids)
    assert response.total == 6
    assert result_ids(response)[0] == near_ids[-3]


async def test_control_characters_are_stripped_from_snippets(db_session: AsyncSession) -> None:
    s = await seed(db_session)
    await make_chunk(
        db_session,
        s.p1,
        text="A strange \x07 passage about attention mechanisms.",
        ordinal=99,
        page_from=30,
        page_to=30,
    )
    await refresh_chunk_tsv(db_session, s.p1.id)
    response = await search(db_session, "attention", mode=SearchMode.FULLTEXT)
    p1_result = next(r for r in response.results if r.paper.id == s.p1.id)
    for passage in p1_result.passages:
        for seg in passage.snippet:
            assert "\x07" not in seg.text
            assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in seg.text)


async def test_fulltext_never_calls_the_llm(db_session: AsyncSession) -> None:
    await seed(db_session)
    llm = StaticEmbedLlm()
    await search(db_session, "attention", llm, mode=SearchMode.FULLTEXT)
    assert llm.embedded == []
