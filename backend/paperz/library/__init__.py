"""The Library view's query layer (design §9.1 Library).

:mod:`paperz.library.predicate` is the library predicate (``papers.in_library`` — the papers the
user added); :mod:`paperz.library.query` builds the free-form ``q`` predicate of ``GET /papers``:
the search box matches **every** term against at least one of the paper's title, an author's
name, the year, or the name/alias of one of its effective labels (see :func:`parse_search_terms`
and :func:`paper_search_predicate`). :mod:`paperz.library.sort` holds the list's sort orders and
keyset cursor, :mod:`paperz.library.counts` the sidebar and paper-page counts.
"""

from paperz.library.predicate import library_predicate
from paperz.library.query import (
    MAX_TERMS,
    effective_label_pairs_query,
    escape_like,
    library_search_predicate,
    paper_search_predicate,
    parse_search_terms,
    unaccent_available,
)

__all__ = [
    "MAX_TERMS",
    "effective_label_pairs_query",
    "escape_like",
    "library_predicate",
    "library_search_predicate",
    "paper_search_predicate",
    "parse_search_terms",
    "unaccent_available",
]
