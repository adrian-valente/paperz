"""The search engine: five ranked lists, RRF fusion, grouping, passages (design §7).

Each mode runs a subset of the five ranked lists — paper full text (``papers.search_tsv``,
``ts_rank_cd``), chunk full text (``chunks.tsv``), annotation full text (``annotations.tsv``),
paper vectors (``papers.embedding <=> q``) and chunk vectors (``chunks.embedding <=> q``) — each
capped at ``RANKED_LIST_DEPTH`` and each restricted by the scope and filters **before** ranking
(:func:`paperz.search.scope.paper_predicate`), so a filter never empties the page after fusion.

The lists are fused at the **paper** level with reciprocal rank fusion (``RRF_K``): a paper's rank
in a passage list is the rank of its best passage. ``matched_by`` records which family (fulltext
/ semantic) matched. Results are grouped by paper, offset-paginated, and each result carries up to
``MAX_PASSAGES_PER_PAPER`` passages — the best chunks (from either chunk list) and annotation hits,
ordered by their own fused score — with ``page_from``/``page_to`` and a snippet
(:mod:`paperz.search.snippets`).

The query embedding is one synchronous ``llm.embed([q])`` call (through the LLM cache and usage
recording, task ``embed``, no paper id) bounded by ``QUERY_EMBEDDING_TIMEOUT_S``. On timeout /
``LlmUnavailable`` / no key (``LlmError``) a ``hybrid`` search falls back to full text with
``degraded`` set; ``semantic`` raises :class:`QueryEmbeddingUnavailable` (the API answers 503);
``fulltext`` never embeds.

HNSW with a post-filter can return too few rows, so the vector lists run with an enlarged
``hnsw.ef_search`` (``SET LOCAL``, transaction-scoped) — see :data:`HNSW_EF_SEARCH`.
"""

import asyncio
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TypeVar
from uuid import UUID

from sqlalchemy import desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from paperz.admin.outputs import attach_primary_types, library_citing_counts
from paperz.contracts.annotations import AnnotationColor
from paperz.contracts.errors import ServiceUnavailable
from paperz.contracts.llm import LlmClient, LlmError
from paperz.contracts.search import (
    QUERY_EMBEDDING_TIMEOUT_S,
    RANKED_LIST_DEPTH,
    RRF_K,
    PassageKind,
    SearchMatch,
    SearchMode,
)
from paperz.labels import service as label_service
from paperz.models.analysis import Chunk
from paperz.models.annotations import Annotation
from paperz.models.papers import Paper
from paperz.models.users import User
from paperz.queue.service import authors_by_paper, list_item
from paperz.schemas.annotations import AuthorRef
from paperz.schemas.search import SearchPassage, SearchResponse, SearchResult
from paperz.search.query import parse_tsquery
from paperz.search.scope import SearchParams, paper_predicate
from paperz.search.snippets import (
    HEADLINE_OPTIONS,
    prefix_segments,
    segments_from_headline,
)

__all__ = [
    "HNSW_EF_SEARCH",
    "QueryEmbeddingUnavailable",
    "SearchParams",
    "run_search",
]

_ENGLISH = text("'english'::regconfig")
_TSQ = text("CAST(:tsq AS tsquery)")

#: ``hnsw.ef_search`` for the vector lists: wide enough that a selective post-filter still finds
#: its matches (the index scan keeps exploring until ``ef_search`` nodes, not ``LIMIT`` rows).
HNSW_EF_SEARCH = max(4 * RANKED_LIST_DEPTH, 400)

#: User-facing ``degraded`` reasons (short; they never contain the exception text, which could
#: carry provider details — let alone the API key).
_DEG_TIMEOUT = (
    f"semantic part skipped: the query embedding did not finish within "
    f"{QUERY_EMBEDDING_TIMEOUT_S:.0f}s; showing full-text results"
)
_DEG_UNAVAILABLE = (
    "semantic part skipped: the embedding provider is unavailable; showing full-text results"
)
_DEG_FAILED = (
    "semantic part skipped: the query embedding failed (no API key or provider error); "
    "showing full-text results"
)


class QueryEmbeddingUnavailable(Exception):
    """``mode=semantic`` but the query embedding could not be computed (no key, provider down,
    timeout). The API answers 503 with a clear detail."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class _ChunkHit:
    paper_id: UUID
    chunk_id: UUID
    page_from: int | None
    page_to: int | None
    text: str


#: A passage-list row: a chunk hit or an annotation hit.
_HitT = TypeVar("_HitT", "_ChunkHit", "_AnnotationHit")


@dataclass(frozen=True)
class _AnnotationHit:
    paper_id: UUID
    annotation_id: UUID
    page: int
    quote: str
    note_md: str | None
    color: AnnotationColor
    user_id: UUID


async def _paper_fts(
    session: AsyncSession, pred: ColumnElement[bool], tsq: str
) -> list[tuple[UUID, float]]:
    """List 1: paper full text, ``ts_rank_cd`` over the trigger-maintained ``papers.search_tsv``."""
    stmt = (
        select(Paper.id, func.ts_rank_cd(Paper.search_tsv, _TSQ).label("score"))
        .where(Paper.search_tsv.op("@@")(_TSQ), pred)
        .order_by(desc("score"), Paper.id)
        .limit(RANKED_LIST_DEPTH)
    )
    rows = (await session.execute(stmt, {"tsq": tsq})).all()
    return [(row[0], float(row[1])) for row in rows]


async def _chunk_fts(session: AsyncSession, pred: ColumnElement[bool], tsq: str) -> list[_ChunkHit]:
    """List 2: chunk full text over ``chunks.tsv`` (english)."""
    stmt = (
        select(
            Chunk.paper_id,
            Chunk.id,
            Chunk.page_from,
            Chunk.page_to,
            Chunk.text,
            func.ts_rank_cd(Chunk.tsv, _TSQ).label("score"),
        )
        .join(Paper, Paper.id == Chunk.paper_id)
        .where(Chunk.tsv.op("@@")(_TSQ), pred)
        .order_by(desc("score"), Chunk.id)
        .limit(RANKED_LIST_DEPTH)
    )
    rows = (await session.execute(stmt, {"tsq": tsq})).all()
    return [
        _ChunkHit(
            paper_id=row[0],
            chunk_id=row[1],
            page_from=row[2],
            page_to=row[3],
            text=row[4],
        )
        for row in rows
    ]


async def _annotation_fts(
    session: AsyncSession, pred: ColumnElement[bool], tsq: str
) -> list[_AnnotationHit]:
    """List 3: annotation full text over ``annotations.tsv`` (quote + note; team-visible)."""
    stmt = (
        select(
            Annotation.paper_id,
            Annotation.id,
            Annotation.page,
            Annotation.quote,
            Annotation.note_md,
            Annotation.color,
            Annotation.user_id,
            func.ts_rank_cd(Annotation.tsv, _TSQ).label("score"),
        )
        .join(Paper, Paper.id == Annotation.paper_id)
        .where(Annotation.tsv.op("@@")(_TSQ), pred)
        .order_by(desc("score"), Annotation.id)
        .limit(RANKED_LIST_DEPTH)
    )
    rows = (await session.execute(stmt, {"tsq": tsq})).all()
    return [
        _AnnotationHit(
            paper_id=row[0],
            annotation_id=row[1],
            page=row[2],
            quote=row[3],
            note_md=row[4],
            color=row[5],
            user_id=row[6],
        )
        for row in rows
    ]


async def _paper_vectors(
    session: AsyncSession, pred: ColumnElement[bool], qvec: list[float]
) -> list[tuple[UUID, float]]:
    """List 4: paper vectors, cosine distance over ``papers.embedding`` (HNSW); returned as
    similarity ``1 - distance``, best first."""
    distance = Paper.embedding.cosine_distance(qvec)
    stmt = (
        select(Paper.id, distance.label("dist"))
        .where(Paper.embedding.is_not(None), pred)
        .order_by("dist", Paper.id)
        .limit(RANKED_LIST_DEPTH)
    )
    rows = (await session.execute(stmt)).all()
    return [(row[0], 1.0 - float(row[1])) for row in rows]


async def _chunk_vectors(
    session: AsyncSession, pred: ColumnElement[bool], qvec: list[float]
) -> list[_ChunkHit]:
    """List 5: chunk vectors, cosine distance over ``chunks.embedding`` (HNSW), best first."""
    distance = Chunk.embedding.cosine_distance(qvec)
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
        .limit(RANKED_LIST_DEPTH)
    )
    rows = (await session.execute(stmt)).all()
    return [
        _ChunkHit(
            paper_id=row[0],
            chunk_id=row[1],
            page_from=row[2],
            page_to=row[3],
            text=row[4],
        )
        for row in rows
    ]


async def _query_embedding(
    llm: LlmClient, q: str, mode: SearchMode
) -> tuple[list[float] | None, SearchMode, str | None]:
    """One ``embed([q])`` call bounded by ``QUERY_EMBEDDING_TIMEOUT_S``. Returns
    ``(vector, mode_used, degraded)``: a ``hybrid`` search that cannot embed falls back to
    ``fulltext`` with a ``degraded`` reason; ``semantic`` raises
    :class:`QueryEmbeddingUnavailable`; ``fulltext`` never calls."""
    if mode is SearchMode.FULLTEXT:
        return None, mode, None
    try:
        result = await asyncio.wait_for(llm.embed([q]), timeout=QUERY_EMBEDDING_TIMEOUT_S)
    except TimeoutError:
        reason = _DEG_TIMEOUT
    except ServiceUnavailable:
        reason = _DEG_UNAVAILABLE
    except LlmError:
        reason = _DEG_FAILED
    else:
        return result.vectors[0], mode, None
    if mode is SearchMode.SEMANTIC:
        raise QueryEmbeddingUnavailable(
            "semantic search needs a query embedding, which is unavailable right now "
            f"({reason}); use mode=hybrid or mode=fulltext"
        )
    return None, SearchMode.FULLTEXT, reason


async def _headline_chunks(
    session: AsyncSession, tsq: str, chunk_ids: list[UUID]
) -> dict[UUID, str]:
    stmt = select(Chunk.id, func.ts_headline(_ENGLISH, Chunk.text, _TSQ, HEADLINE_OPTIONS)).where(
        Chunk.id.in_(chunk_ids)
    )
    rows = (await session.execute(stmt, {"tsq": tsq})).all()
    return {row[0]: str(row[1]) for row in rows}


async def _headline_annotations(
    session: AsyncSession, tsq: str, annotation_ids: list[UUID]
) -> dict[UUID, str]:
    document = func.concat(Annotation.quote, " ", Annotation.note_md)
    stmt = select(
        Annotation.id, func.ts_headline(_ENGLISH, document, _TSQ, HEADLINE_OPTIONS)
    ).where(Annotation.id.in_(annotation_ids))
    rows = (await session.execute(stmt, {"tsq": tsq})).all()
    return {row[0]: str(row[1]) for row in rows}


async def run_search(
    session: AsyncSession, *, llm: LlmClient, params: SearchParams
) -> SearchResponse:
    """Run the search described by ``params`` and return the response page.

    Raises :class:`QueryEmbeddingUnavailable` when ``mode=semantic`` and the query embedding
    could not be computed (the API answers 503).
    """
    qvec, mode_used, degraded = await _query_embedding(llm, params.q, params.mode)
    wants_fts = params.mode is not SearchMode.SEMANTIC
    tsq = await parse_tsquery(session, params.q) if wants_fts else None

    pred = await paper_predicate(session, params)

    paper_scores: dict[UUID, float] = defaultdict(float)
    matched: dict[UUID, set[SearchMatch]] = defaultdict(set)
    passage_scores: dict[tuple[str, UUID], float] = defaultdict(float)
    passage_hits: dict[tuple[str, UUID], _ChunkHit | _AnnotationHit] = {}
    fts_passage_keys: set[tuple[str, UUID]] = set()

    def _fuse_paper_list(family: SearchMatch, rows: list[tuple[UUID, float]]) -> None:
        for rank, (paper_id, _score) in enumerate(rows, start=1):
            paper_scores[paper_id] += 1.0 / (RRF_K + rank)
            matched[paper_id].add(family)

    def _fuse_passage_list(
        family: SearchMatch,
        rows: Sequence[_HitT],
        key_of: Callable[[_HitT], tuple[str, UUID]],
        is_fts: bool,
    ) -> None:
        seen: set[UUID] = set()
        for rank, row in enumerate(rows, start=1):
            if row.paper_id not in seen:
                seen.add(row.paper_id)
                paper_scores[row.paper_id] += 1.0 / (RRF_K + rank)
                matched[row.paper_id].add(family)
            key = key_of(row)
            passage_scores[key] += 1.0 / (RRF_K + rank)
            passage_hits[key] = row
            if is_fts:
                fts_passage_keys.add(key)

    if tsq is not None:
        _fuse_paper_list(SearchMatch.FULLTEXT, await _paper_fts(session, pred, tsq))
        _fuse_passage_list(
            SearchMatch.FULLTEXT,
            await _chunk_fts(session, pred, tsq),
            lambda row: ("chunk", row.chunk_id),
            is_fts=True,
        )
        _fuse_passage_list(
            SearchMatch.FULLTEXT,
            await _annotation_fts(session, pred, tsq),
            lambda row: ("annotation", row.annotation_id),
            is_fts=True,
        )
    if qvec is not None:
        # In paper scope the vector lists are post-filtered to one paper: widen the scan budget
        # so its chunks are found even when they are far from the query (on pgvector < 0.8 a
        # post-filtered HNSW scan could miss them; a wide ef_search is safe on every version).
        # (pgvector caps ef_search at 1000)
        ef_search = HNSW_EF_SEARCH if params.paper_id is None else 1000
        await session.execute(text(f"SET LOCAL hnsw.ef_search = {ef_search}"))
        _fuse_paper_list(SearchMatch.SEMANTIC, await _paper_vectors(session, pred, qvec))
        _fuse_passage_list(
            SearchMatch.SEMANTIC,
            await _chunk_vectors(session, pred, qvec),
            lambda row: ("chunk", row.chunk_id),
            is_fts=False,
        )

    ordered = sorted(paper_scores, key=lambda pid: (-paper_scores[pid], pid))
    total = len(ordered)
    page_ids = ordered[params.offset : params.offset + params.limit]

    # Passages of the page's papers, best first, capped at this call's max_passages.
    passages_by_paper: dict[UUID, list[tuple[tuple[str, UUID], float]]] = defaultdict(list)
    for key, score in passage_scores.items():
        passages_by_paper[passage_hits[key].paper_id].append((key, score))
    selected: dict[UUID, list[tuple[str, UUID]]] = {}
    for paper_id in page_ids:
        ranked = sorted(
            passages_by_paper.get(paper_id, []),
            key=lambda item: (-item[1], item[0][0], item[0][1]),
        )
        selected[paper_id] = [key for key, _score in ranked[: max(1, params.max_passages)]]

    # Snippets: ts_headline for full-text hits, the passage start for vector-only hits.
    chunk_headlines: dict[UUID, str] = {}
    annotation_headlines: dict[UUID, str] = {}
    if tsq is not None:
        chunk_ids = [
            key[1]
            for paper_id in page_ids
            for key in selected[paper_id]
            if key[0] == "chunk" and key in fts_passage_keys
        ]
        annotation_ids = [
            key[1] for paper_id in page_ids for key in selected[paper_id] if key[0] == "annotation"
        ]
        if chunk_ids:
            chunk_headlines = await _headline_chunks(session, tsq, chunk_ids)
        if annotation_ids:
            annotation_headlines = await _headline_annotations(session, tsq, annotation_ids)

    user_names: dict[UUID, str] = {}
    annotation_keys = [
        key for paper_id in page_ids for key in selected[paper_id] if key[0] == "annotation"
    ]
    annotation_user_ids = [
        hit.user_id
        for key in annotation_keys
        if (hit := passage_hits.get(key)) is not None and isinstance(hit, _AnnotationHit)
    ]
    if annotation_user_ids:
        rows = (
            await session.execute(
                select(User.id, User.name).where(User.id.in_(annotation_user_ids))
            )
        ).all()
        user_names = {row[0]: row[1] for row in rows}

    # The paper rows of the page, in the library-row shape (like GET /papers).
    papers = (
        (await session.execute(select(Paper).where(Paper.id.in_(page_ids)))).scalars().all()
        if page_ids
        else []
    )
    paper_by_id = {paper.id: paper for paper in papers}
    authors = await authors_by_paper(session, page_ids)
    counts = await library_citing_counts(session, page_ids)
    items = await attach_primary_types(
        session,
        [
            list_item(paper_by_id[pid], authors.get(pid, []), citing_count=counts.get(pid, 0))
            for pid in page_ids
        ],
    )
    items = await label_service.attach_label_chips(session, items)

    results: list[SearchResult] = []
    for item in items:
        passages: list[SearchPassage] = []
        for key in selected[item.id]:
            hit = passage_hits[key]
            if key[0] == "chunk":
                assert isinstance(hit, _ChunkHit)
                headline = chunk_headlines.get(key[1])
                snippet = (
                    segments_from_headline(headline)
                    if headline is not None
                    else prefix_segments(hit.text)
                )
                passages.append(
                    SearchPassage(
                        kind=PassageKind.CHUNK,
                        chunk_id=hit.chunk_id,
                        page_from=hit.page_from,
                        page_to=hit.page_to,
                        snippet=snippet,
                    )
                )
            else:
                assert isinstance(hit, _AnnotationHit)
                headline = annotation_headlines.get(key[1])
                snippet = (
                    segments_from_headline(headline)
                    if headline is not None
                    else prefix_segments(hit.quote)
                )
                passages.append(
                    SearchPassage(
                        kind=PassageKind.ANNOTATION,
                        annotation_id=hit.annotation_id,
                        page_from=hit.page,
                        page_to=hit.page,
                        snippet=snippet,
                        author=AuthorRef(id=hit.user_id, name=user_names.get(hit.user_id, "")),
                        color=hit.color,
                    )
                )
        results.append(
            SearchResult(
                paper=item,
                score=paper_scores[item.id],
                matched_by=[
                    family
                    for family in (SearchMatch.FULLTEXT, SearchMatch.SEMANTIC)
                    if family in matched[item.id]
                ],
                passages=passages,
            )
        )
    return SearchResponse(
        results=results,
        total=total,
        limit=params.limit,
        offset=params.offset,
        mode_used=mode_used,
        degraded=degraded,
    )
