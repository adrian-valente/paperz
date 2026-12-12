"""The library predicate (sprint 6, library model).

"In the library" means exactly ``papers.in_library`` — the papers the user added. Every other
paper is a reference (created from a reference list, never processed) and appears only through
a library paper's references, Cited by, and the graph.

:func:`library_predicate` is the single implementation; ``GET /papers``
(:mod:`paperz.api.papers`), the library counts (:mod:`paperz.library.counts`) and the search's
``scope=library`` (:mod:`paperz.search.scope`) all apply it, so the list, the counts and the
default search scope can never drift apart.
"""

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from paperz.models.papers import Paper

__all__ = ["library_predicate"]


async def library_predicate(session: AsyncSession) -> ColumnElement[bool]:
    """The Library's predicate on ``papers``: keep the papers the user added to the library
    (``in_library = true``).

    ``session`` is currently unused: the predicate reads no runtime setting."""
    return Paper.in_library.is_(True)
