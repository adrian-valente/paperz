"""Adversarial review tests for T44 — query parsing / SQL safety.

``parse_tsquery`` post-processes tsquery *text* that is later bound as ``CAST(:tsq AS tsquery)``.
These tests try to smuggle anything through the user query that is not a quoted tsquery lexeme or
a tsquery operator: quotes, backslashes, ``'); DROP``, ``:*``, ``!``, ``<->``, ``&``, unicode,
NUL bytes, 300-char inputs. The invariant: the returned string, with every quoted lexeme removed,
may contain only tsquery operator characters — and it must cast back to a tsquery unchanged.
"""

import re

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.search import SearchMode
from paperz.search.engine import SearchParams, run_search
from paperz.search.query import parse_tsquery
from tests.test_t44_support import StaticEmbedLlm, make_paper

pytestmark = pytest.mark.db

#: One quoted lexeme of a tsquery text form (single quotes doubled inside).
_LEXEME_RE = re.compile(r"'(?:[^']|'')*'")

#: What may remain outside lexemes: whitespace and the tsquery text alphabet
#: (``& | ! ( ) <->`` plus the ``:*`` prefix suffix).
_OPERATORS_ONLY_RE = re.compile(r"^[\s&|!()<>:*-]*$")

HOSTILE_QUERIES = [
    "'",
    '"',
    "''",
    "'; DROP TABLE papers; --",
    "'); DROP TABLE papers;--",
    "a'; DELETE FROM papers; SELECT '",
    "a'::text",
    "\\",
    "\\\\",
    ":*",
    "a:*",
    "!*",
    "!",
    "&",
    "|",
    "<->",
    "<>",
    "-",
    "--",
    "/*",
    "*/",
    "(",
    ")",
    "()",
    "&|!",
    "a & b | !c",
    "foo'bar",
    "a'b'c",
    "'or'1'='1",
    "1=1; --",
    "%s",
    "{}",
    "pg_sleep(10)",
    "'; SELECT pg_sleep(10); --",
    "attention' & 'graph",
    "🚀",
    "🚀🚀🚀",
    "ünïcödé queri",
    "a\x00b",
    "\x00",
    "attention\x00",
    "x" * 300,
    "word " * 59 + "word'",
    "a <-> b:*",
    "-term:*",
    '"unclosed',
    "the",
    "OR",
    "a OR b OR",
]


async def _cast_roundtrip(session: AsyncSession, tsq_text: str) -> str:
    row = await session.execute(text("SELECT CAST(:t AS tsquery)::text"), {"t": tsq_text})
    return str(row.scalar_one())


async def test_hostile_queries_produce_only_tsquery_text(db_session: AsyncSession) -> None:
    for q in HOSTILE_QUERIES:
        tsq = await parse_tsquery(db_session, q)  # must never raise
        if tsq is None:
            continue
        assert tsq not in ("", "''"), q
        # Nothing outside quoted lexemes but tsquery operators may remain.
        remainder = _LEXEME_RE.sub("", tsq)
        assert _OPERATORS_ONLY_RE.match(remainder), (q, tsq, remainder)
        # The text must cast to a tsquery and serialize back to itself (a valid, stable tsquery).
        assert await _cast_roundtrip(db_session, tsq) == tsq, (q, tsq)


async def test_hostile_queries_in_run_search_never_error_and_never_lose_data(
    db_session: AsyncSession,
) -> None:
    paper = await make_paper(
        db_session, title="Attention mechanisms", abstract="A paper about attention."
    )
    await db_session.flush()
    from sqlalchemy import func, select

    from paperz.models.papers import Paper

    before = (await db_session.execute(select(func.count(Paper.id)))).scalar_one()
    for q in HOSTILE_QUERIES:
        response = await run_search(
            db_session,
            llm=StaticEmbedLlm(),
            params=SearchParams(q=q, mode=SearchMode.FULLTEXT),
        )
        assert response.total in (0, 1), (q, response.total)
        if response.results:
            assert response.results[0].paper.id == paper.id
    after = (await db_session.execute(select(func.count(Paper.id)))).scalar_one()
    assert after == before  # no hostile query dropped or mutated anything


async def test_nul_byte_query_does_not_raise(db_session: AsyncSession) -> None:
    # A NUL byte is rejected by PostgreSQL's text input; the parser must turn it into
    # "nothing parseable" (None), never an unhandled exception (which would be a 500).
    tsq = await parse_tsquery(db_session, "att\x00ention")
    assert tsq is None or "attention" not in tsq
