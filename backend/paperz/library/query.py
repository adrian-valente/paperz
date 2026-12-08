"""Free-form library search over title, author, year and effective labels (R4; design §9.1).

The Library's search box (``GET /papers?q=…``) is one free-form query: ``q`` is split into
**terms** — whitespace-separated, double-quoted phrases stay one term, at most
:data:`MAX_TERMS` terms are used, surrounding punctuation is trimmed (see
:func:`parse_search_terms`). A paper matches when **every** term matches at least one of:

- the title (case-insensitive substring — so the last term also works as a prefix while
  typing),
- an author's name (``paper_authors`` → ``authors``, substring),
- the year (a 4-digit term equal to ``papers.year``),
- the name or an alias of one of the paper's **effective** labels
  (:mod:`paperz.labels.effective`, merged labels resolved to their target).

Everything is one SQL query with ``EXISTS`` subqueries — no N+1. ``%``, ``_`` and ``\\`` in a
term are escaped, so they match literally (:func:`escape_like`).

Accents: matching compares with ``ILIKE`` (i.e. ``lower()`` on both sides). When the
``unaccent`` extension is installed in the database (:func:`unaccent_available`), both sides
are additionally passed through ``unaccent()``, so ``cafe`` matches ``Café``. paperz's
migrations do not create the extension yet, so without it accents must match exactly —
that limitation is documented on :func:`unaccent_available`.
"""

import string

from sqlalchemy import and_, func, literal, or_, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import Subquery

from paperz.labels.effective import effective_row
from paperz.models.labels import Label, LabelAlias, PaperLabel
from paperz.models.papers import Author, Paper, PaperAuthor

__all__ = [
    "MAX_TERMS",
    "effective_label_pairs_query",
    "escape_like",
    "library_search_predicate",
    "paper_search_predicate",
    "parse_search_terms",
    "unaccent_available",
]

#: At most this many terms of ``q`` are used (the rest is ignored).
MAX_TERMS = 8

#: Characters trimmed from both ends of a term (punctuation, quotes, dashes, …). ``+``, ``#``,
#: ``%``, ``_`` and ``\\`` are kept: they end or constitute real terms (C++, C#, 50%, a_b,
#: backslash paths) and are escaped as literals in the ILIKE pattern anyway. The non-ASCII
#: trims are the typographic quotes/dashes, written as escapes (ruff RUF001).
_KEEP = "+#%_\\"
_TRIM_CHARS = (
    "".join(char for char in string.punctuation if char not in _KEEP)
    + "\u201c\u201d\u2018\u2019\u00ab\u00bb\u2039\u203a\u2013\u2014\u2026"
)


def parse_search_terms(q: str) -> list[str]:
    """Split ``q`` into search terms: whitespace separates terms, a double-quoted section
    stays one term (``"bitter lesson"`` → ``bitter lesson``), at most :data:`MAX_TERMS` terms
    are kept, surrounding punctuation is trimmed and empty terms are dropped.

    >>> parse_search_terms('  vaswani 2017 ')
    ['vaswani', '2017']
    >>> parse_search_terms('"bitter lesson" sutton, 2019!')
    ['bitter lesson', 'sutton', '2019']
    """
    terms: list[str] = []
    current: list[str] = []
    in_quotes = False
    for char in q:
        if char == '"':
            in_quotes = not in_quotes
            continue
        if char.isspace() and not in_quotes:
            if current:
                terms.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        terms.append("".join(current))
    cleaned: list[str] = []
    for raw in terms[:MAX_TERMS]:
        term = raw.strip(_TRIM_CHARS)
        if term:
            cleaned.append(term)
    return cleaned


def escape_like(value: str) -> str:
    """Escape the ILIKE wildcards so ``value`` matches literally (``%``, ``_``, ``\\``)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_pattern(term: str) -> str:
    return f"%{escape_like(term)}%"


async def unaccent_available(session: AsyncSession) -> bool:
    """Whether the ``unaccent`` extension is installed in this database, in which case
    :func:`paper_search_predicate` compares accent-insensitively.

    paperz's migrations (0001 enables ``vector`` and ``pg_trgm`` only) do **not** create
    ``unaccent`` yet, so today this is normally false and accents must match exactly —
    creating the extension (a one-line migration, ``CREATE EXTENSION IF NOT EXISTS
    unaccent``; it is a trusted extension since Postgres 13) turns the accent-insensitive
    path on without any code change.
    """
    row = await session.execute(
        text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'unaccent')")
    )
    return bool(row.scalar())


def _match(
    column: ColumnElement[str] | InstrumentedAttribute[str], pattern: str, unaccent: bool
) -> ColumnElement[bool]:
    """``column ILIKE pattern`` (case-insensitive; accent-insensitive when ``unaccent``),
    with the ILIKE wildcards of ``pattern`` already escaped by the caller."""
    if unaccent:
        return func.unaccent(column).ilike(func.unaccent(literal(pattern)), escape="\\")
    return column.ilike(literal(pattern), escape="\\")


def effective_label_pairs_query(paper_filter: ColumnElement[bool] | None = None) -> Subquery:
    """A ``SELECT paper_id, label_id`` of every effective (paper, label) pair with the label
    resolved to its merge target — the same rule as
    :func:`paperz.labels.effective.effective_label_pairs`, but over all papers (the walk is
    over the small ``labels`` table, so it stays cheap). Used correlated to ``Paper.id`` by
    :func:`_label_term_predicate`, and by :mod:`paperz.library.counts` with ``paper_filter``
    restricting the pairs to a paper set (e.g. the library papers)."""
    walk = select(Label.id.label("label_id"), Label.id.label("target_id")).cte(
        name="library_label_walk", recursive=True
    )
    walk = walk.union(
        select(walk.c.label_id, Label.merged_into.label("target_id"))
        .join(Label, Label.id == walk.c.target_id)
        .where(Label.merged_into.is_not(None))
    )
    roots = (
        select(walk.c.label_id, walk.c.target_id)
        .where(
            ~select(1)
            .select_from(Label)
            .where(Label.id == walk.c.target_id, Label.merged_into.is_not(None))
            .exists()
        )
        .subquery("library_label_root")
    )
    stmt = (
        select(PaperLabel.paper_id, roots.c.target_id.label("label_id"))
        .join(roots, roots.c.label_id == PaperLabel.label_id)
        .where(effective_row())
    )
    if paper_filter is not None:
        stmt = stmt.where(paper_filter)
    return stmt.subquery("library_effective_pairs")


def _label_term_predicate(pattern: str, pairs: Subquery, unaccent: bool) -> ColumnElement[bool]:
    """The paper carries an effective label (merged labels resolved) whose **name or an
    alias** matches ``pattern``."""
    return (
        select(1)
        .select_from(pairs)
        .join(Label, Label.id == pairs.c.label_id)
        .where(
            pairs.c.paper_id == Paper.id,
            or_(
                _match(Label.name, pattern, unaccent),
                select(1)
                .select_from(LabelAlias)
                .where(
                    LabelAlias.label_id == Label.id,
                    _match(LabelAlias.alias, pattern, unaccent),
                )
                .exists(),
            ),
        )
        .exists()
    )


def _term_predicate(term: str, pairs: Subquery, unaccent: bool) -> ColumnElement[bool]:
    """One term matches at least one of: title, an author's name, the year (4-digit terms
    only), an effective label's name or alias."""
    pattern = _like_pattern(term)
    branches: list[ColumnElement[bool]] = [
        _match(func.coalesce(Paper.title, ""), pattern, unaccent),
        select(1)
        .select_from(PaperAuthor)
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(PaperAuthor.paper_id == Paper.id, _match(Author.name, pattern, unaccent))
        .exists(),
    ]
    if len(term) == 4 and term.isascii() and term.isdigit():
        branches.append(Paper.year == int(term))
    branches.append(_label_term_predicate(pattern, pairs, unaccent))
    return or_(*branches)


def paper_search_predicate(q: str, *, unaccent: bool) -> ColumnElement[bool]:
    """The ``q`` predicate on ``papers``: every parsed term matches (see the module docstring).
    An empty term list (e.g. ``q`` is only punctuation) is no filter (``TRUE``)."""
    terms = parse_search_terms(q)
    if not terms:
        return true()
    pairs = effective_label_pairs_query()
    return and_(*[_term_predicate(term, pairs, unaccent) for term in terms])


async def library_search_predicate(session: AsyncSession, q: str) -> ColumnElement[bool]:
    """The ``q`` predicate with the database's accent setting resolved
    (:func:`unaccent_available`)."""
    return paper_search_predicate(q, unaccent=await unaccent_available(session))
