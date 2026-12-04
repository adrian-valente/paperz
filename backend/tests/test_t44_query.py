"""T44: query parsing — ``websearch_to_tsquery`` semantics plus prefix on the last term, never
raising on odd input (planning/2026-12-04-sprint-4.md T44).

``parse_tsquery`` returns the tsquery text form; ``None`` means "nothing parseable" (the engine
then answers with empty results, not a 500). The prefix is visible in the text form as ``:*``
after the last lexeme.
"""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.search.query import parse_tsquery

pytestmark = pytest.mark.db


async def test_plain_terms_are_anded(db_session: AsyncSession) -> None:
    # The query ends mid-term (a word character), so the last term is prefix-matched.
    assert await parse_tsquery(db_session, "graph neural") == "'graph' & 'neural':*"


async def test_prefix_on_the_last_term_while_typing(db_session: AsyncSession) -> None:
    # "attent" is mid-term: the last lexeme gets :* so "attention" matches.
    tsq = await parse_tsquery(db_session, "graph attent")
    assert tsq == "'graph' & 'attent':*"


async def test_no_prefix_when_the_query_ends_with_a_quote_or_operator(
    db_session: AsyncSession,
) -> None:
    assert await parse_tsquery(db_session, '"exact phrase"') == "'exact' <-> 'phrase'"
    assert await parse_tsquery(db_session, "-excluded") == "!'exclud':*"


async def test_quoted_phrase_or_and_negation_keep_websearch_semantics(
    db_session: AsyncSession,
) -> None:
    assert await parse_tsquery(db_session, '"exact phrase" -excluded') == (
        "'exact' <-> 'phrase' & !'exclud':*"
    )
    assert await parse_tsquery(db_session, "foo OR bar") == "'foo' | 'bar':*"


async def test_explicit_user_prefix_is_kept(db_session: AsyncSession) -> None:
    # websearch_to_tsquery drops a literal ":*" on PG16; the parser re-adds it.
    assert await parse_tsquery(db_session, "neural:*") == "'neural':*"


async def test_unterminated_quote_being_typed(db_session: AsyncSession) -> None:
    # While typing a phrase the closing quote is missing; the phrase is still parsed and the
    # last element gets the prefix.
    tsq = await parse_tsquery(db_session, '"graph attent')
    assert tsq == "'graph' <-> 'attent':*"


async def test_odd_inputs_never_raise_and_parse_to_none_or_empty(db_session: AsyncSession) -> None:
    for q in ['"', "-", ":*", "&|!", "!", "()", "\\", "the", "OR"]:
        # ("x:" parses to "'x'" and "a & b" to "'b':*" — odd but harmless, not errors.)
        tsq = await parse_tsquery(db_session, q)
        assert tsq is None or tsq in ("", "''"), (q, tsq)


async def test_unicode_and_emoji(db_session: AsyncSession) -> None:
    assert await parse_tsquery(db_session, "ünïcödé queri") == "'ünïcödé' & 'queri':*"
    # An emoji-only query parses to nothing.
    assert await parse_tsquery(db_session, "🚀") is None


async def test_long_query(db_session: AsyncSession) -> None:
    q = "word " * 59 + "word"  # 299 chars, under the API's 300-char cap
    assert len(q) <= 300
    tsq = await parse_tsquery(db_session, q)
    assert tsq is not None and tsq.endswith("'word':*")


async def test_stopword_last_term_gets_no_prefix(db_session: AsyncSession) -> None:
    # "the" is an english stopword: it contributes nothing, so the previous term is not prefixed.
    assert await parse_tsquery(db_session, "graph the") == "'graph'"
    # ...but while it is still being typed ("th" is not a stopword) it is.
    assert await parse_tsquery(db_session, "graph th") == "'graph' & 'th':*"
