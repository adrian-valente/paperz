"""Stable citation keys for papers (design §4.1: ``citation_key``, e.g. ``smith2021graph``).

The key is ``surnameYearFirstword``: the ASCII-folded, lowercase surname of the first author,
the publication year, and the first *significant* (non-stopword) word of the title. When the
key is already taken by another paper, a letter suffix is appended: ``smith2021graph``,
``smith2021grapha``, ``smith2021graphb``, ...

:func:`base_citation_key` and friends are pure functions; :func:`ensure_citation_key` is the
database side, which finds a free suffix and writes it inside a savepoint so a concurrent
insert that grabbed the same key cannot poison the caller's transaction.
"""

import re
import unicodedata
from collections.abc import Iterator
from itertools import count, product
from string import ascii_lowercase
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Author, Paper, PaperAuthor

__all__ = [
    "LEADING_STOPWORDS",
    "assignable_key",
    "author_surname",
    "base_citation_key",
    "ensure_citation_key",
    "first_significant_word",
]

#: Words ignored while scanning the start of a title for its first significant word.
LEADING_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "but",
        "or",
        "nor",
        "for",
        "yet",
        "so",
        "on",
        "in",
        "at",
        "of",
        "to",
        "via",
        "by",
        "with",
        "without",
        "from",
        "into",
        "onto",
        "over",
        "under",
        "between",
        "through",
        "during",
        "up",
        "down",
        "out",
        "off",
    }
)

_WORD_RE = re.compile(r"[a-z0-9]+")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _ascii_fold(text: str) -> str:
    """Fold to plain ASCII (``Müller`` -> ``Muller``, ``naïve`` -> ``naive``)."""
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")


def author_surname(name: str) -> str:
    """The surname of a display name: the part before a comma, else the last token.

    ASCII-folded, lowercased, alphanumeric only (``O'Brien`` -> ``obrien``). ``"anon"`` when no
    usable name is given.
    """
    name = name.strip()
    if not name:
        return "anon"
    if "," in name:
        name = name.split(",", 1)[0]
    tokens = name.split()
    surname = tokens[-1] if tokens else ""
    folded = _ascii_fold(surname).lower()
    cleaned = _NON_ALNUM_RE.sub("", folded)
    return cleaned or "anon"


def first_significant_word(title: str | None) -> str:
    """The first word of ``title`` that is not a leading stopword, ASCII-folded and lowercase.

    ``"The Graph of Networks"`` -> ``"graph"``. ``"paper"`` when nothing usable remains.
    """
    if not title:
        return "paper"
    words: list[str] = _WORD_RE.findall(_ascii_fold(title).lower())
    for word in words:
        if word not in LEADING_STOPWORDS:
            return word
    return "paper"


def base_citation_key(title: str | None, first_author: str | None, year: int | None) -> str:
    """The unsuffixed ``surnameYearFirstword`` key for one paper (pure function)."""
    surname = author_surname(first_author) if first_author else "anon"
    word = first_significant_word(title)
    year_part = str(year) if year is not None else "nd"
    return f"{surname}{year_part}{word}"


def _suffixes() -> Iterator[str]:
    """``a`` .. ``z``, ``aa`` .. ``az``, ``ba`` .. — appended to a base key on collision."""
    for length in count(1):
        for combo in product(ascii_lowercase, repeat=length):
            yield "".join(combo)


def _suffixes_with_empty() -> Iterator[str]:
    yield ""
    yield from _suffixes()


def assignable_key(taken: set[str], base: str) -> str:
    """The first of ``base``, ``base + "a"``, ``base + "b"``, ... not in ``taken`` (pure)."""
    for suffix in _suffixes_with_empty():
        candidate = base + suffix
        if candidate not in taken:
            return candidate
    raise RuntimeError("unreachable: infinite suffix space")  # pragma: no cover


async def _first_author_name(session: AsyncSession, paper_id: UUID) -> str | None:
    # limit(1): position 0 should be unique, but be robust if legacy rows disagree.
    stmt = (
        select(Author.name)
        .join(PaperAuthor, PaperAuthor.author_id == Author.id)
        .where(PaperAuthor.paper_id == paper_id, PaperAuthor.position == 0)
        .order_by(PaperAuthor.position)
        .limit(1)
    )
    name: str | None = (await session.execute(stmt)).scalar_one_or_none()
    return name


async def ensure_citation_key(
    session: AsyncSession, paper: Paper, *, first_author: str | None = None
) -> str:
    """Make sure ``paper`` has a unique ``citation_key`` and return it.

    The key is derived from the paper's title, first author and year; on collision with another
    row the next free suffix is used. The write happens inside a savepoint, so a concurrent
    transaction that took the same key only rolls back the savepoint, not the caller's
    transaction — the loop then retries with the next suffix.

    Concurrency note: a savepoint rollback *expires* the ORM instance, so every attribute read
    happens once up front into locals; after an ``IntegrityError`` the loop only writes
    (``setattr``), never reads, the expired instance (reading would lazy-load and raise
    ``MissingGreenlet`` in async context).
    """
    # Read all attributes before the first savepoint: the retry loop below must not touch
    # expired attributes after a rollback.
    paper_id = paper.id
    current_key = paper.citation_key
    if current_key is not None:
        return current_key
    title = paper.title
    year = paper.year
    if first_author is None:
        first_author = await _first_author_name(session, paper_id)
    base = base_citation_key(title, first_author, year)
    for _ in range(1000):
        taken_rows = await session.execute(
            select(Paper.citation_key).where(
                Paper.citation_key.startswith(base, autoescape=True), Paper.id != paper_id
            )
        )
        taken = {row[0] for row in taken_rows if row[0] is not None}
        key = assignable_key(taken, base)
        paper.citation_key = None
        # Flush pending changes first: a savepoint rollback undoes everything flushed inside
        # it, so the savepoint must contain only the citation_key write.
        await session.flush()
        try:
            async with session.begin_nested():
                paper.citation_key = key
                await session.flush()
        except IntegrityError:
            # Another transaction grabbed ``key`` between the SELECT and the flush.
            continue
        return key
    raise RuntimeError(f"could not assign a unique citation key with base {base!r}")
