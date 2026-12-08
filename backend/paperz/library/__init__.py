"""The Library view's query layer (follow-up round R4, design §9.1 Library).

:mod:`paperz.library.query` builds the free-form ``q`` predicate of ``GET /papers``: the search
box matches **every** term against at least one of the paper's title, an author's name, the
year, or the name/alias of one of its effective labels (see :func:`parse_search_terms` and
:func:`paper_search_predicate`).
"""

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
    "library_search_predicate",
    "paper_search_predicate",
    "parse_search_terms",
    "unaccent_available",
]
