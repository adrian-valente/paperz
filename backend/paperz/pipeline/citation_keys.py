"""Stable citation keys for papers (design §4.1: ``citation_key``, e.g. ``smith2021graph``).

The key is ``surnameYearFirstword``: the ASCII-folded, lowercase surname of the first author,
the publication year, and the first *significant* (non-stopword) word of the title. When the
key is already taken by another paper, a letter suffix is appended: ``smith2021graph``,
``smith2021grapha``, ``smith2021graphb``, ...

**When a paper gets a key (R7).** A paper added by identifier has no metadata yet, and assigning
it a key then would make the add request wait on the citation-key unique index whenever another
transaction (e.g. the worker's long parse transaction) holds an uncommitted key — the 2026-12-05
live hang. So a paper carries a key only once its metadata allows one: at least a title or a
first author (:func:`keyable_metadata`); while it has neither, ``citation_key`` is ``NULL``
(allowed by the partial unique index) and the add path never touches that index. Once metadata
is filled (resolve step, or any upsert that fills title/author/year), the key is computed if
missing — or **recomputed** if the stored key is a *placeholder* (:func:`is_placeholder_key`: a
key built while the author, year or title was missing, recognizable because
:func:`base_citation_key` substitutes ``anon`` / ``nd`` / ``paper`` for the missing field). A
key built from complete metadata never changes (users cite it); when a placeholder is renamed,
``[@old]`` citations in review pages and their revisions are rewritten to ``[@new]``.

:func:`base_citation_key` and friends are pure functions; :func:`ensure_citation_key` is the
database side, which finds a free suffix and writes it inside a savepoint so a concurrent
insert that grabbed the same key cannot poison the caller's transaction.
"""

import re
import unicodedata
from collections.abc import Iterator, Sequence
from itertools import count, product
from string import ascii_lowercase
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.models.papers import Author, Paper, PaperAuthor
from paperz.models.reviews import ReviewPage, ReviewPageRevision
from paperz.reviews.citations import rename_citation_key

__all__ = [
    "LEADING_STOPWORDS",
    "assignable_key",
    "author_surname",
    "base_citation_key",
    "ensure_citation_key",
    "first_significant_word",
    "is_placeholder_key",
    "keyable_metadata",
    "rewrite_review_citations",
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


#: The year part of a key built by :func:`base_citation_key` (four digits).
_KEY_YEAR_RE = re.compile(r"\d{4}")


def keyable_metadata(title: str | None, first_author: str | None) -> bool:
    """Whether the metadata allows a citation key at all: at least a title or a first author.

    A paper with neither carries ``citation_key = NULL`` (the partial unique index allows it),
    so the add-by-identifier path never writes the citation-key index at all.
    """
    return bool((title or "").strip()) or bool((first_author or "").strip())


def is_placeholder_key(
    key: str, title: str | None, first_author: str | None, year: int | None
) -> bool:
    """Whether the stored ``key`` is a *placeholder* that must be rebuilt from the current
    metadata: a key built while author, year or title was missing, which the metadata now
    improves on.

    - A key that already starts with :func:`base_citation_key` of the current metadata is kept
      (it is the best key the metadata allows, collision suffix included): this keeps keys of
      papers that will never have a year stable, and never moves a suffix.
    - Otherwise the key is rebuilt only when it carries the marks of missing metadata:
      ``base_citation_key`` substitutes ``anon`` for a missing author, ``nd`` for a missing
      year and ``paper`` for a missing title word, so the key starts with ``anon``, has no
      4-digit year, or has ``paper`` right after its year. A key built from **complete**
      metadata never changes, even when the metadata later changes (a corrected title or year
      from a source): users cite it.
    """
    if key.startswith(base_citation_key(title, first_author, year)):
        return False
    if key.startswith("anon"):
        return True
    year_match = _KEY_YEAR_RE.search(key)
    if year_match is None:
        return True
    return key[year_match.end() :].startswith("paper")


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


async def rewrite_review_citations(
    session: AsyncSession, old_key: str, new_key: str | None
) -> set[tuple[str, UUID]]:
    """Rewrite ``[@old_key]`` citations to ``[@new_key]`` in every current review page and every
    revision (``new_key=None`` removes the citation — a paper without a key cannot be cited).

    Returns the set of ``(table_name, row id)`` rewritten. Citation keys are ``[a-z0-9]+``, so
    the ``LIKE`` prefilter is safe; the exact rewrite is done in Python by
    :func:`paperz.reviews.citations.rename_citation_key`.
    """
    rewritten: set[tuple[str, UUID]] = set()

    def _rewrite(
        rows: Sequence[ReviewPage] | Sequence[ReviewPageRevision], table_name: str, pk: str
    ) -> None:
        for row in rows:
            content = rename_citation_key(row.content_md, old_key, new_key)
            if content != row.content_md:
                row.content_md = content
                rewritten.add((table_name, getattr(row, pk)))

    pages = (
        (
            await session.execute(
                select(ReviewPage).where(ReviewPage.content_md.like(f"%{old_key}%"))
            )
        )
        .scalars()
        .all()
    )
    _rewrite(pages, ReviewPage.__tablename__, "label_id")
    revisions = (
        (
            await session.execute(
                select(ReviewPageRevision).where(ReviewPageRevision.content_md.like(f"%{old_key}%"))
            )
        )
        .scalars()
        .all()
    )
    _rewrite(revisions, ReviewPageRevision.__tablename__, "id")
    await session.flush()
    return rewritten


async def ensure_citation_key(
    session: AsyncSession, paper: Paper, *, first_author: str | None = None
) -> str | None:
    """Make sure ``paper`` has a proper citation key when its metadata allows one; return it.

    - Key present and not a placeholder → returned unchanged: a key built from complete
      metadata never changes (users cite it).
    - Key missing or placeholder, and the paper has at least a title or a first author → the key
      is (re)computed from the current metadata; on collision with another row the next free
      suffix is used. The write happens inside a savepoint, so a concurrent transaction that
      took the same key only rolls back the savepoint, not the caller's transaction — the loop
      then retries with the next suffix. When a placeholder key is renamed, ``[@old]`` →
      ``[@new]`` is rewritten in current review pages and their revisions.
    - Neither title nor first author → ``citation_key`` is set to ``NULL`` and ``None`` is
      returned: the partial unique index allows NULL, so this path (the add-by-identifier one)
      never touches the citation-key unique index and can never wait on another transaction's
      uncommitted key.

    Concurrency note: a savepoint rollback *expires* the ORM instance, so every attribute read
    happens once up front into locals; after an ``IntegrityError`` the loop only writes
    (``setattr``), never reads, the expired instance (reading would lazy-load and raise
    ``MissingGreenlet`` in async context).
    """
    # Read all attributes before the first savepoint: the retry loop below must not touch
    # expired attributes after a rollback.
    paper_id = paper.id
    current_key = paper.citation_key
    title = paper.title
    year = paper.year
    if first_author is None:
        first_author = await _first_author_name(session, paper_id)
    if not keyable_metadata(title, first_author):
        # No title and no first author: no key. A stored key here is necessarily a placeholder
        # (metadata is only filled, never cleared), so clear it and drop its citations.
        if current_key is not None:
            paper.citation_key = None
            await session.flush()
            await rewrite_review_citations(session, current_key, None)
        return None
    if current_key is not None and not is_placeholder_key(current_key, title, first_author, year):
        return current_key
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
        if current_key is not None and current_key != key:
            await rewrite_review_citations(session, current_key, key)
        return key
    raise RuntimeError(f"could not assign a unique citation key with base {base!r}")
