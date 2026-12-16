"""The search engine's per-call paper filter and passage cap (sprint 7 lane C1's lane extension
for the chat's paper-scope ``search_library``).

``SearchParams.paper_id`` restricts every ranked list to one paper **before** ranking (so the
paper cannot be crowded out of a library-wide top-N), and ``SearchParams.max_passages`` lifts
the per-paper passage cap for that call. Both default to the previous behaviour, so the REST
callers and the existing search tests are unaffected (they run unchanged in the suite).
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import FakeLlmClient
from paperz.contracts.search import MAX_PASSAGES_PER_PAPER, SearchMode
from paperz.models.papers import Paper
from paperz.models.users import User
from paperz.search.engine import SearchParams, run_search
from tests.test_search_support import make_chunk, make_paper, make_user, refresh_chunk_tsv

pytestmark = pytest.mark.db_session


async def _seed_library(db_session: AsyncSession) -> tuple[User, Paper]:
    user = await make_user(db_session)
    target = await make_paper(db_session, title="BERT: pre-training", abstract="masking tokens")
    other = await make_paper(db_session, title="Other paper", abstract="masking tokens too")
    for i in range(6):
        await make_chunk(
            db_session,
            target,
            text=f"BERT chunk {i} about masking tokens.",
            ordinal=i,
            page_from=i + 1,
            page_to=i + 1,
        )
    for i in range(6):
        await make_chunk(
            db_session,
            other,
            text=f"other chunk {i} masking masking masking.",
            ordinal=i,
            page_from=1,
            page_to=1,
        )
    await refresh_chunk_tsv(db_session, target.id)
    await refresh_chunk_tsv(db_session, other.id)
    return user, target


async def test_paper_id_restricts_every_list_to_that_paper(db_session: AsyncSession) -> None:
    _user, target = await _seed_library(db_session)
    llm = FakeLlmClient()
    params = SearchParams(q="masking", mode=SearchMode.FULLTEXT, paper_id=target.id)
    response = await run_search(db_session, llm=llm, params=params)
    assert [r.paper.id for r in response.results] == [target.id]
    assert response.total == 1
    assert len(response.results[0].passages) == MAX_PASSAGES_PER_PAPER  # default cap kept


async def test_paper_id_cannot_be_crowded_out_of_a_library_wide_top_n(
    db_session: AsyncSession,
) -> None:
    """Without the filter, the other paper outranks the target (more matching chunks); with the
    filter, the target is the only result even though it would not make a small page."""
    _user, target = await _seed_library(db_session)
    llm = FakeLlmClient()
    wide = await run_search(
        db_session, llm=llm, params=SearchParams(q="masking", mode=SearchMode.FULLTEXT, limit=1)
    )
    assert wide.results[0].paper.title == "Other paper"
    filtered = await run_search(
        db_session,
        llm=llm,
        params=SearchParams(q="masking", mode=SearchMode.FULLTEXT, limit=1, paper_id=target.id),
    )
    assert [r.paper.id for r in filtered.results] == [target.id]


async def test_max_passages_lifts_the_per_paper_cap_for_this_call(db_session: AsyncSession) -> None:
    _user, target = await _seed_library(db_session)
    llm = FakeLlmClient()
    params = SearchParams(
        q="masking", mode=SearchMode.FULLTEXT, paper_id=target.id, max_passages=15
    )
    response = await run_search(db_session, llm=llm, params=params)
    assert len(response.results[0].passages) == 6  # all of the target's chunks, not 3


async def test_defaults_are_unchanged_for_existing_callers(db_session: AsyncSession) -> None:
    _user, _target = await _seed_library(db_session)
    llm = FakeLlmClient()
    response = await run_search(
        db_session, llm=llm, params=SearchParams(q="masking", mode=SearchMode.FULLTEXT)
    )
    assert all(len(r.passages) <= MAX_PASSAGES_PER_PAPER for r in response.results)
    assert {r.paper.title for r in response.results} == {"BERT: pre-training", "Other paper"}


async def test_paper_scope_semantic_list_finds_the_paper_in_a_large_library(
    db_session: AsyncSession,
) -> None:
    """The vector lists run with an HNSW scan plus the paper post-filter; in a large library
    the scope paper's chunks (far from the query) must still be found in paper scope."""
    from tests.test_search_support import StaticEmbedLlm, unit

    await make_user(db_session)
    target = await make_paper(db_session, title="BERT", abstract="masking")
    # the scope paper's chunks are FAR from the query vector
    for i in range(5):
        await make_chunk(
            db_session,
            target,
            text=f"BERT far chunk {i} masking.",
            ordinal=i,
            page_from=i + 1,
            page_to=i + 1,
            embedding=unit(5 + i),
        )
    # many other papers' chunks are NEAR the query, filling the HNSW scan budget
    for j in range(40):
        other = await make_paper(db_session, title=f"Near {j}", abstract="masking")
        for i in range(30):
            noise = [0.0] * 1024
            noise[0] = 1.0
            noise[(j * 30 + i) % 900 + 100] = 0.001  # near unit(0), distinct
            await make_chunk(
                db_session,
                other,
                text=f"near chunk {j}-{i} masking.",
                ordinal=i,
                page_from=1,
                page_to=1,
                embedding=noise,
            )
    llm = StaticEmbedLlm(vector=unit(0))
    params = SearchParams(q="masking", mode=SearchMode.HYBRID, paper_id=target.id, max_passages=15)
    response = await run_search(db_session, llm=llm, params=params)
    assert [r.paper.id for r in response.results] == [target.id]
    assert response.results[0].passages, "the scope paper's chunks were found semantically"
    semantic = [p for p in response.results[0].passages if "chunk" in str(p.kind)]
    assert semantic
    # and the semantic family matched
    assert any("semantic" in str(m) for m in response.results[0].matched_by)
