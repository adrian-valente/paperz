"""Query parsing for the search engine (design §7; planning/2026-12-04-sprint-4.md T44).

Mixed-domain user text is parsed with ``websearch_to_tsquery('english', q)`` semantics — quoted
phrases (``"exact phrase"``), ``OR``, negation (``-term``) — plus **prefix matching on the last
term** while typing (``... & last:*``). Odd input never raises: a query that parses to nothing
returns ``None`` and the caller answers with empty results, not a 500.

PostgreSQL's ``websearch_to_tsquery`` (16) silently drops an explicit ``:*``, so the prefix is
added afterwards: the parsed tsquery's text form carries one quoted lexeme per term, and ``:*``
is inserted after the last one (inside a phrase being typed, that is the phrase's last element,
which is exactly the term being typed). The result is validated once with a savepoint-wrapped
``::tsquery`` cast before use; on any error the unprefixed parse (or ``plainto_tsquery`` as the
last resort, which never raises) is used instead.
"""

import re

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

__all__ = ["parse_tsquery"]

#: A query ending in a word character (or an explicit ``*``) is "mid-term": the last term gets
#: prefix matching.
_MID_TERM_RE = re.compile(r"[\w*]$", re.UNICODE)

#: The last word token of a query (the term being typed).
_LAST_TOKEN_RE = re.compile(r"[\w]+$", re.UNICODE)

#: One quoted lexeme of a tsquery's text form (``'...''...'`` — single quotes are doubled inside).
_LEXEME_RE = re.compile(r"'(?:[^']|'')*'")

_ENGLISH = text("'english'::regconfig")


async def _websearch_text(session: AsyncSession, query: str) -> str | None:
    """``websearch_to_tsquery('english', query)`` as text, or ``None`` when it errors (the call
    runs in a savepoint so a syntax error cannot poison the caller's transaction)."""
    try:
        async with session.begin_nested():
            row = await session.execute(
                text("SELECT websearch_to_tsquery('english'::regconfig, :q)::text"), {"q": query}
            )
            return str(row.scalar_one())
    except DBAPIError:
        return None


async def _plainto_text(session: AsyncSession, query: str) -> str | None:
    """``plainto_tsquery`` (AND of all terms) as text — the last-resort parse, it never raises."""
    try:
        async with session.begin_nested():
            row = await session.execute(
                text("SELECT plainto_tsquery('english'::regconfig, :q)::text"), {"q": query}
            )
            return str(row.scalar_one())
    except DBAPIError:
        return None


async def _is_stopword(session: AsyncSession, token: str) -> bool:
    """Whether ``token`` alone produces an empty ``english`` tsvector (a stopword like ``the``:
    it contributes nothing to the parse, so prefixing it — or an earlier term instead of it —
    would be wrong)."""
    row = await session.execute(select(func.to_tsvector(_ENGLISH, token)))
    tsv = str(row.scalar_one())
    return tsv in ("", "''")


async def _parses(session: AsyncSession, tsquery_text: str) -> bool:
    """Whether ``tsquery_text`` casts back to a valid ``tsquery`` (savepoint-wrapped)."""
    try:
        async with session.begin_nested():
            await session.execute(text("SELECT CAST(:t AS tsquery)"), {"t": tsquery_text})
            return True
    except DBAPIError:
        return False


def _prefix_last_lexeme(tsquery_text: str) -> str:
    """``:*`` after the last quoted lexeme of a tsquery's text form (``'a' & 'b'`` →
    ``'a' & 'b':*``; a phrase ``'a' <-> 'b'`` → ``'a' <-> 'b':*``). No lexeme → unchanged."""
    matches = list(_LEXEME_RE.finditer(tsquery_text))
    if not matches:
        return tsquery_text
    last = matches[-1]
    end = last.end()
    if tsquery_text[end : end + 2] == ":*":
        return tsquery_text
    return f"{tsquery_text[:end]}:*{tsquery_text[end:]}"


async def parse_tsquery(session: AsyncSession, q: str) -> str | None:
    """Parse the user query into a tsquery **text** form (to bind as ``:tsq::tsquery``), or
    ``None`` when nothing parseable remains (empty results, never an error).

    ``websearch_to_tsquery('english', q)`` semantics; when ``q`` ends mid-term (word character,
    or an explicit ``*``) the last lexeme of the parse gets ``:*`` — unless the last token is a
    stopword, which contributes nothing to the parse. The prefixed variant is validated with a
    ``::tsquery`` cast before use; the unprefixed parse is the fallback, and ``plainto_tsquery``
    the last resort.
    """
    parsed = await _websearch_text(session, q)
    if parsed is None:
        parsed = await _plainto_text(session, q)
    if parsed is None or parsed in ("", "''"):
        return None
    if _MID_TERM_RE.search(q):
        token = _LAST_TOKEN_RE.search(q)
        stopword = token is not None and await _is_stopword(session, token.group())
        if not stopword or q.endswith("*"):
            prefixed = _prefix_last_lexeme(parsed)
            if prefixed != parsed and await _parses(session, prefixed):
                return prefixed
    return parsed
