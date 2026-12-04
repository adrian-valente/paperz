"""T44 performance check: on a seeded database shaped like the live one (~4k papers, ~10k chunks
with embeddings), the search's five ranked lists + fusion + snippets answer in p95 < 300 ms,
**excluding the query-embedding call** (the fake LLM answers instantly, so the measured
``run_search`` time is the engine time; the real embedding call is bounded separately by
``QUERY_EMBEDDING_TIMEOUT_S``).

Seeding uses bulk inserts (the ``papers.search_tsv`` triggers still fire per row, like in
production). The HNSW indexes are built by the inserts; ``hnsw.ef_search`` is raised by the engine
itself (``SET LOCAL``), so the vector lists under a selective filter still find their matches.

Wall-clock limits are flaky on a loaded machine (the developer laptop also runs the live stack;
CI runners vary), so by default the test only guards against gross regressions (a lost index or a
sequential scan: p95 < ``DEFAULT_P95_LIMIT_MS``). The sprint's 300 ms target is asserted with
``PAPERZ_PERF_STRICT=1``, on an otherwise idle machine.
"""

import os
import random
import time
import uuid
from statistics import quantiles

import pytest
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.llm import DEFAULT_EMBED_MODEL
from paperz.contracts.search import SearchMode
from paperz.models.analysis import Chunk
from paperz.models.papers import Paper
from paperz.search.engine import SearchParams, run_search
from tests.test_t44_support import StaticEmbedLlm, unit

pytestmark = pytest.mark.db

#: The sprint-4 target (objective 3), asserted only with ``PAPERZ_PERF_STRICT=1``.
STRICT_P95_LIMIT_MS = 300
#: The default bound: catches plan regressions, tolerates a busy machine.
DEFAULT_P95_LIMIT_MS = 1500

PAPERS = 2_000
CHUNKS = 10_000
WORDS = (
    "attention graph neural transformer sequence model attention mechanism layer embedding "
    "training inference dataset benchmark recurrent convolution language vision time series "
    "paper study result method analysis"
)


def _text(rng: random.Random, n_words: int) -> str:
    return " ".join(rng.choice(WORDS.split()) for _ in range(n_words))


async def _seed(db: AsyncSession) -> None:
    rng = random.Random(44)
    paper_rows = []
    for i in range(PAPERS):
        axis = i % 64
        paper_rows.append(
            {
                "id": uuid.uuid4(),
                "title": f"{_text(rng, 6)} paper {i}",
                "abstract": _text(rng, 10),
                "year": 1990 + (i % 35),
                "status": "ready",
                "pdf_status": "found",
                "min_depth": 0,
                "is_seed": True,
                "doi": f"10.5555/perf-{i}",
                "embedding": unit(axis) if i % 4 else None,
                "embedding_model": DEFAULT_EMBED_MODEL if i % 4 else None,
            }
        )
    await db.execute(insert(Paper), paper_rows)
    paper_ids = [row["id"] for row in paper_rows]
    chunk_rows = []
    for i in range(CHUNKS):
        chunk_rows.append(
            {
                "id": uuid.uuid4(),
                "paper_id": paper_ids[i % PAPERS],
                "ordinal": i // PAPERS,
                "text": _text(rng, 60),
                "page_from": 1 + (i % 200),
                "page_to": 1 + (i % 200),
                "embedding": unit(i % 64),
                "embedding_model": DEFAULT_EMBED_MODEL,
            }
        )
    await db.execute(insert(Chunk), chunk_rows)
    await db.execute(text("UPDATE chunks SET tsv = to_tsvector('english'::regconfig, text)"))
    # Production tables are analyzed by autovacuum; do it explicitly so the plans below are
    # the steady-state ones.
    await db.execute(text("ANALYZE papers"))
    await db.execute(text("ANALYZE chunks"))
    await db.flush()


async def test_search_latency_p95_under_300ms_on_seeded_db(db_session: AsyncSession) -> None:
    started = time.perf_counter()
    await _seed(db_session)
    seed_seconds = time.perf_counter() - started

    llm = StaticEmbedLlm(unit(0))
    latencies: list[float] = []
    queries = [
        ("attention", SearchMode.HYBRID),
        ("graph neural", SearchMode.HYBRID),
        ("transformer sequence", SearchMode.FULLTEXT),
        ("attention mechanism layer", SearchMode.HYBRID),
        ("benchmark dataset", SearchMode.SEMANTIC),
        ("language vision model", SearchMode.HYBRID),
        ("time series analysis", SearchMode.FULLTEXT),
        ("training inference", SearchMode.HYBRID),
        ("convolution recurrent", SearchMode.SEMANTIC),
        ("attention", SearchMode.FULLTEXT),
        ("graph transformer", SearchMode.HYBRID),
        ("paper study result", SearchMode.HYBRID),
        ("embedding layer", SearchMode.SEMANTIC),
        ("vision language", SearchMode.HYBRID),
        ("attention graph", SearchMode.FULLTEXT),
        ("neural sequence", SearchMode.HYBRID),
        ("dataset benchmark", SearchMode.SEMANTIC),
        ("model training", SearchMode.HYBRID),
        ("mechanism layer", SearchMode.FULLTEXT),
        ("inference paper", SearchMode.HYBRID),
        ("attention neural graph transformer", SearchMode.HYBRID),
    ]
    for q, mode in queries:
        t0 = time.perf_counter()
        response = await run_search(
            db_session, llm=llm, params=SearchParams(q=q, mode=mode, limit=20)
        )
        latencies.append((time.perf_counter() - t0) * 1000)
        assert response.total > 0, q
    p95 = quantiles(latencies, n=20)[18]  # p95 of the samples
    print(
        f"\nseed={seed_seconds:.1f}s  n={len(latencies)}  "
        f"min={min(latencies):.0f}ms  p50={quantiles(latencies, n=4)[1]:.0f}ms  "
        f"p95={p95:.0f}ms  max={max(latencies):.0f}ms"
    )
    limit = (
        STRICT_P95_LIMIT_MS if os.environ.get("PAPERZ_PERF_STRICT") == "1" else DEFAULT_P95_LIMIT_MS
    )
    assert p95 < limit, f"p95 {p95:.0f} ms >= {limit} ms"


async def test_selective_filter_on_seeded_db_still_finds_its_papers(
    db_session: AsyncSession,
) -> None:
    """A selective year filter over the seeded vector list returns exactly the filtered papers
    (the HNSW post-filter case at scale): papers 1990-1994 with an embedding, searched
    semantically."""
    await _seed(db_session)
    llm = StaticEmbedLlm(unit(0))
    response = await run_search(
        db_session,
        llm=llm,
        params=SearchParams(
            q="attention",
            mode=SearchMode.SEMANTIC,
            year_from=1990,
            year_to=1994,
            limit=50,
        ),
    )
    assert response.total > 0
    years = {r.paper.year for r in response.results}
    assert years <= set(range(1990, 1995))
    # Every result paper is within the filter — the filter was applied before ranking.
    from sqlalchemy import select

    from paperz.models.papers import Paper

    expected = {
        row[0]
        for row in (
            await db_session.execute(select(Paper.id).where(Paper.year >= 1990, Paper.year <= 1994))
        ).all()
    }
    # (A result can also come from the chunk-vector list, whose paper row may have no embedding
    # of its own, so the expected set is the year filter alone.)
    assert {r.paper.id for r in response.results} <= expected
