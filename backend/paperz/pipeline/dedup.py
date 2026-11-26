"""Deduplication: find the existing ``papers`` row for a source record (design §4.1).

Matching order (design §4.1 "Deduplication"):

1. by external ID, in the order DOI → arXiv → S2 → PMID/PMCID, against the ``papers`` columns;
2. then against ``paper_aliases`` (IDs of merged-away rows, so old links still resolve);
3. then fuzzy: pg_trgm title similarity ≥ 0.9 **and** equal first-author surname **and** year
   within ±1 (a preprint and its published version differ by at most one year).

A preprint and its published version are one paper (design §4.1); the fuzzy rule is what links
them when the sources report disjoint ID sets.
"""

import re
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.sources import ExternalIds, Identifier, IdKind, SourcePaper
from paperz.models.papers import Author, Paper, PaperAlias, PaperAuthor
from paperz.pipeline.citation_keys import author_surname

__all__ = [
    "ID_COLUMNS",
    "TITLE_SIMILARITY_THRESHOLD",
    "YEAR_TOLERANCE",
    "find_existing",
    "normalize_title",
]

#: pg_trgm ``similarity()`` threshold for the fuzzy title match (design §4.1).
TITLE_SIMILARITY_THRESHOLD = 0.9

#: Published and preprint versions of one paper may differ by one year.
YEAR_TOLERANCE = 1

#: How many high-similarity candidates to inspect for the author/year check.
_FUZZY_CANDIDATE_LIMIT = 50

_WS_RE = re.compile(r"\s+")

#: :class:`IdKind` -> the ``papers`` column holding that ID (also used by ``upsert.py``).
ID_COLUMNS: dict[IdKind, str] = {
    IdKind.DOI: "doi",
    IdKind.ARXIV: "arxiv_id",
    IdKind.S2: "s2_id",
    IdKind.PMID: "pmid",
    IdKind.PMCID: "pmcid",
}


@dataclass(frozen=True)
class _Candidate:
    """What ``find_existing`` knows about the incoming record."""

    ids: ExternalIds
    title: str | None
    first_author: str | None
    year: int | None


def _candidate(source: SourcePaper | Identifier) -> _Candidate:
    if isinstance(source, Identifier):
        ids = ExternalIds(**{ID_COLUMNS[source.kind]: source.value})
        return _Candidate(ids=ids, title=None, first_author=None, year=None)
    first_author = source.authors[0].name if source.authors else None
    return _Candidate(
        ids=source.ids, title=source.title, first_author=first_author, year=source.year
    )


def normalize_title(title: str) -> str:
    """Lowercase and collapse whitespace — the form used for lock keys and similarity."""
    return _WS_RE.sub(" ", title.strip().lower())


def _year_compatible(existing: int | None, incoming: int | None) -> bool:
    """The ±1 rule. An unknown year on the *stored* row cannot contradict the incoming one, so
    it is treated as compatible; an unknown incoming year is not enough to fuzzy-match at all
    (checked by the caller)."""
    if existing is None or incoming is None:
        return True
    return abs(existing - incoming) <= YEAR_TOLERANCE


async def _by_id_column(session: AsyncSession, identifier: Identifier) -> Paper | None:
    column = getattr(Paper, ID_COLUMNS[identifier.kind])
    stmt = select(Paper).where(column == identifier.value)
    return (await session.execute(stmt)).scalar_one_or_none()


async def _by_alias(session: AsyncSession, identifier: Identifier) -> Paper | None:
    stmt = (
        select(Paper)
        .join(PaperAlias, PaperAlias.paper_id == Paper.id)
        .where(PaperAlias.kind == identifier.kind, PaperAlias.value == identifier.value)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _fuzzy_match(session: AsyncSession, candidate: _Candidate) -> Paper | None:
    """pg_trgm similarity ≥ threshold + first-author surname + year ±1."""
    if not candidate.title or candidate.first_author is None or candidate.year is None:
        # Without title, first author and year the three-part rule cannot be evaluated.
        return None
    title = normalize_title(candidate.title)
    similarity = func.similarity(func.lower(Paper.title), title)
    stmt = (
        select(Paper, Author.name)
        .join(PaperAuthor, (PaperAuthor.paper_id == Paper.id) & (PaperAuthor.position == 0))
        .join(Author, Author.id == PaperAuthor.author_id)
        .where(similarity >= TITLE_SIMILARITY_THRESHOLD)
        .order_by(similarity.desc())
        .limit(_FUZZY_CANDIDATE_LIMIT)
    )
    rows = (await session.execute(stmt)).all()
    wanted_surname = author_surname(candidate.first_author)
    for paper, author_name in rows:
        if author_surname(author_name) != wanted_surname:
            continue
        if not _year_compatible(paper.year, candidate.year):
            continue
        return paper
    return None


async def find_existing(session: AsyncSession, source: SourcePaper | Identifier) -> Paper | None:
    """Return the existing :class:`Paper` matching ``source``, or ``None``.

    ``source`` is a full :class:`SourcePaper` (ID match first, then fuzzy title match) or a bare
    :class:`Identifier` (ID match only).
    """
    candidate = _candidate(source)
    identifiers = candidate.ids.identifiers()  # DOI, arXiv, S2, PMID, PMCID order
    for identifier in identifiers:
        paper = await _by_id_column(session, identifier)
        if paper is not None:
            return paper
    for identifier in identifiers:
        paper = await _by_alias(session, identifier)
        if paper is not None:
            return paper
    return await _fuzzy_match(session, candidate)
