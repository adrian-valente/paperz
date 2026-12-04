"""Adversarial review tests for T44 — the engine: RRF details, pagination stability, the
selective-filter/HNSW case at scale, and snippet edge cases."""

import uuid
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.contracts.search import RRF_K, SearchMode
from paperz.models.analysis import Chunk
from paperz.models.papers import Paper
from paperz.schemas.search import SnippetSegment
from paperz.search.engine import SearchParams, run_search
from paperz.search.snippets import prefix_segments, segments_from_headline
from tests.test_t44_support import (
    StaticEmbedLlm,
    assign_label,
    make_annotation,
    make_artifact,
    make_chunk,
    make_label,
    make_paper,
    make_pool,
    make_user,
    refresh_chunk_tsv,
    unit,
)

pytestmark = pytest.mark.db


def _is_single_rrf_contribution(score: float, max_rank: int = 4) -> bool:
    """Whether ``score`` is exactly one list contribution ``1/(RRF_K + rank)`` (not a sum)."""
    return any(score == pytest.approx(1.0 / (RRF_K + rank)) for rank in range(1, max_rank + 1))


async def test_paper_rank_in_a_passage_list_counts_only_the_best_passage(
    db_session: AsyncSession,
) -> None:
    """A paper with two matching chunks in one list contributes 1/(K+best_rank) to its own
    fused score exactly once — not once per passage."""
    p = await make_paper(db_session, title="Zebra paper", abstract="Nothing relevant here.")
    other = await make_paper(db_session, title="Other paper", abstract="About attention too.")
    c1 = await make_chunk(db_session, p, text="attention one", ordinal=0)
    c2 = await make_chunk(db_session, p, text="attention two", ordinal=1)
    c3 = await make_chunk(db_session, other, text="attention three", ordinal=0)
    await refresh_chunk_tsv(db_session, p.id)
    await refresh_chunk_tsv(db_session, other.id)
    response = await run_search(
        db_session,
        llm=StaticEmbedLlm(),
        params=SearchParams(q="attention", mode=SearchMode.FULLTEXT),
    )
    assert response.total == 2
    by_id = {r.paper.id: r for r in response.results}
    # p does not match the paper-level FTS list (title/abstract have no "attention"), so its
    # whole fused score comes from the chunk list: exactly ONE contribution (its best passage's
    # rank), never the sum over its two passages.
    assert _is_single_rrf_contribution(by_id[p.id].score, max_rank=3), by_id[p.id].score
    # "other" matches the paper list at rank 1 plus its chunk: two contributions.
    assert not _is_single_rrf_contribution(by_id[other.id].score, max_rank=3)
    # The passages, by contrast, are per-passage: p carries both its chunks, other its one.
    p_passages = [pg for pg in by_id[p.id].passages if pg.kind.value == "chunk"]
    assert {pg.chunk_id for pg in p_passages} == {c1.id, c2.id}
    assert [pg.chunk_id for pg in by_id[other.id].passages] == [c3.id]


async def test_pagination_is_stable_and_disjoint_under_score_ties(db_session: AsyncSession) -> None:
    ids: list[UUID] = []
    for i in range(25):
        paper = await make_paper(
            db_session,
            title=f"Identical paper {i}",
            abstract="Exactly the same attention text.",
            year=2000,
        )
        ids.append(paper.id)
    seen: list[UUID] = []
    for offset in (0, 10, 20):
        page = await run_search(
            db_session,
            llm=StaticEmbedLlm(),
            params=SearchParams(q="attention", mode=SearchMode.FULLTEXT, limit=10, offset=offset),
        )
        assert page.total == 25
        seen.extend(r.paper.id for r in page.results)
    assert len(seen) == 25 and len(set(seen)) == 25  # no duplicates, nobody lost
    assert set(seen) == set(ids)


async def test_matched_by_when_only_a_passage_list_matches(db_session: AsyncSession) -> None:
    p = await make_paper(db_session, title="No title match", abstract="Nothing here.")
    await make_chunk(db_session, p, text="attention only in the chunk", ordinal=0)
    await refresh_chunk_tsv(db_session, p.id)
    response = await run_search(
        db_session,
        llm=StaticEmbedLlm(),
        params=SearchParams(q="attention", mode=SearchMode.FULLTEXT),
    )
    assert len(response.results) == 1
    result = response.results[0]
    assert result.paper.id == p.id
    assert result.matched_by == ["fulltext"]
    assert result.passages and result.passages[0].kind.value == "chunk"


async def test_selective_label_filter_at_scale_finds_every_labelled_paper(
    db_session: AsyncSession,
) -> None:
    """1% selectivity (10 of 1000 papers, 5k chunks) over the HNSW lists: the enlarged
    ef_search must still return exactly the labelled papers — the post-filter case."""
    pool = await make_pool(db_session, f"Review pool {uuid.uuid4().hex[:6]}")
    label = await make_label(db_session, pool, "Near")
    paper_rows: list[dict[str, Any]] = []
    for i in range(1000):
        paper_rows.append(
            {
                "id": uuid.uuid4(),
                "title": f"Filler paper {i}",
                "abstract": "A paper about filler content and methods.",
                "year": 2000,
                "status": "ready",
                "pdf_status": "found",
                "min_depth": 0,
                "is_seed": True,
                "doi": f"10.5555/rev-{uuid.uuid4().hex}",
                "embedding": unit(100 + (i % 800)),
                "embedding_model": DEFAULT_EMBED_MODEL,
            }
        )
    await db_session.execute(insert(Paper), paper_rows)
    paper_ids = [r["id"] for r in paper_rows]
    chunk_rows: list[dict[str, Any]] = []
    for i in range(5000):
        chunk_rows.append(
            {
                "id": uuid.uuid4(),
                "paper_id": paper_ids[i % 1000],
                "ordinal": i // 1000,
                "text": f"Chunk {i} about attention mechanisms in models.",
                "page_from": 1,
                "page_to": 1,
                "embedding": unit(100 + (i % 800)),
                "embedding_model": DEFAULT_EMBED_MODEL,
            }
        )
    await db_session.execute(insert(Chunk), chunk_rows)
    await db_session.execute(text("ANALYZE papers"))
    await db_session.execute(text("ANALYZE chunks"))
    labelled: list[UUID] = []
    for i in range(10):
        pid = paper_ids[i]
        row = (await db_session.execute(select(Paper).where(Paper.id == pid))).scalar_one()
        await assign_label(db_session, row, label)
        labelled.append(pid)
    await db_session.flush()

    response = await run_search(
        db_session,
        llm=StaticEmbedLlm(unit(0)),
        params=SearchParams(q="attention", mode=SearchMode.SEMANTIC, label_id=label.id, limit=50),
    )
    assert response.total == 10
    assert set(r.paper.id for r in response.results) == set(labelled)

    # The chunk-vector list's plan under the selective filter, with the REAL predicate: EXPLAIN
    # the same statement the engine runs (literal binds), under the engine's ef_search.
    from sqlalchemy.dialects import postgresql

    from paperz.search.scope import paper_predicate

    pred = await paper_predicate(
        db_session, SearchParams(q="attention", mode=SearchMode.SEMANTIC, label_id=label.id)
    )
    distance = Chunk.embedding.cosine_distance(unit(0))
    stmt = (
        select(
            Chunk.paper_id,
            Chunk.id,
            Chunk.page_from,
            Chunk.page_to,
            Chunk.text,
            distance.label("dist"),
        )
        .join(Paper, Paper.id == Chunk.paper_id)
        .where(Chunk.embedding.is_not(None), pred)
        .order_by("dist", Chunk.id)
        .limit(200)
    )
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]  # sqlalchemy stubs
    compile_fn: Any = stmt.compile
    compiled = compile_fn(dialect=dialect, compile_kwargs={"literal_binds": True})
    await db_session.execute(text("SET LOCAL hnsw.ef_search = 800"))
    plan = (await db_session.execute(text("EXPLAIN (FORMAT TEXT) " + str(compiled)))).all()
    plan_text = "\n".join(str(r[0]) for r in plan)
    print("\nPLAN:\n" + plan_text)
    # Either the HNSW index drives the scan (post-filtered, ef_search enlarged by the engine) or
    # the planner drives from the selective label side — both are complete for the results.
    assert "chunks" in plan_text


async def test_snippet_edge_cases(db_session: AsyncSession) -> None:
    user = await make_user(db_session)
    p = await make_paper(db_session, title="Snippet paper", abstract="About attention.")
    artifact = await make_artifact(db_session, p)
    # An annotation with no note: the headline document is the quote alone.
    await make_annotation(db_session, p, artifact, user, quote="a quoted attention passage")
    # A very long chunk with the match at the very end.
    long_text = ("filler word " * 4000) + "attention at the end"
    await make_chunk(db_session, p, text=long_text, ordinal=0)
    # A chunk whose text itself contains the headline marker characters.
    await make_chunk(db_session, p, text="attention with \ue000 marker inside", ordinal=1)
    await refresh_chunk_tsv(db_session, p.id)

    response = await run_search(
        db_session,
        llm=StaticEmbedLlm(),
        params=SearchParams(q="attention", mode=SearchMode.FULLTEXT),
    )
    result = next(r for r in response.results if r.paper.id == p.id)
    for passage in result.passages:
        joined = "".join(seg.text for seg in passage.snippet)
        assert joined  # non-empty snippet
        for seg in passage.snippet:
            assert seg.text  # no empty segments
            assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in seg.text), seg.text
            assert "\ue000" not in seg.text and "\ue001" not in seg.text
        if passage.kind.value == "chunk":
            # The headline window is bounded (MaxWords=40), even for a 50k-char chunk.
            assert len(joined) < 2000, len(joined)


def test_prefix_segments_edge_cases() -> None:
    # No space in the first 240 chars: hard cut at 240 with an ellipsis.
    segs = prefix_segments("x" * 500)
    assert segs == [SnippetSegment(text="x" * 240 + " …", match=False)]
    # Empty / control-only text.
    assert prefix_segments("") == []
    assert prefix_segments("\x00\x07") == []
    # Short text passes through unchanged.
    assert prefix_segments("short text") == [SnippetSegment(text="short text", match=False)]


def test_segments_from_headline_marker_in_text() -> None:
    # If the source text itself contained a marker char, the split must not crash and the
    # markers must not survive into segments.
    headline = "before \ue000matched\ue001 after \ue000"
    segs = segments_from_headline(headline)
    assert all("\ue000" not in s.text and "\ue001" not in s.text for s in segs)
    assert [s.match for s in segs] == [False, True, False]
