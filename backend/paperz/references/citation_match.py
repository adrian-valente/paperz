"""The citation-key matcher (R3, follow-up round 2026-12-14): matching a raw reference to a
candidate work by the details it was cited with — first-author surname, year, venue, volume and
first page — instead of by title (PNAS-style bibliographies print no article titles, only
"Hubel & Wiesel (1962) J. Physiol. 160, 106-154").

Everything here is **pure** (no I/O, no database): the job builds a :class:`CitationKey` from the
raw edge's stored ``raw_*`` columns and a list of :class:`CitationCandidate` from a source's
answer (NCBI ECitMatch + ESummary, or Crossref ``query.bibliographic``), and :func:`accept`
picks the first candidate in rank order that passes the acceptance rule. **A source's score is
never enough** — the measured prototype's one wrong top-1 (a 2018 reprint of a 1975 book) had
the *highest* Crossref score (135.2); only the rule decides.

The rule (measured by hand on live data: 223 accepted matches, 0 wrong):

- **strict**: first-author surname equal (accents/case/hyphens/apostrophes normalized) AND
  |Δyear| ≤ 1 AND (volume equal OR first page equal, numeric part, first number of a range) AND
  venue compatible;
- **relaxed** (GROBID author-order errors): the candidate's first author is *any* written
  author AND volume AND first page are *both* equal AND the venue is compatible AND |Δyear| ≤ 1.

Venue compatibility: the written venue's tokens are, in order, prefixes of the candidate's
full-name tokens ("J Physiol" against "Journal of Physiology", "Exp Brain Res" against
"Experimental Brain Research", "Phys Rev E" against "Physical Review E" — note this also
accepts "Brain Res" against "Experimental Brain Research"), or the written venue equals one of
the candidate's short titles. A missing candidate venue is **not** compatible.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

__all__ = [
    "CitationCandidate",
    "CitationKey",
    "accept",
    "build_bibliographic_query",
    "citation_key",
    "first_page_of",
    "normalize_number",
    "normalize_surname",
    "relaxed_match",
    "strict_match",
    "surname_of",
    "venue_compatible",
    "venue_tokens",
]

#: Dash variants a page range or volume can use: hyphen, en dash, em dash (built with chr() so
#: the source stays ASCII, ruff's ambiguous-unicode check).
_DASH = "-" + chr(0x2013) + chr(0x2014)
_RANGE_SPLIT_RE = re.compile("[" + _DASH + "]")
_NON_DIGIT_RE = re.compile(r"\D")
_NON_ALPHA_RE = re.compile(r"[^A-Za-z]")

#: Venue stopwords dropped from both sides before comparing (``&`` produces no token at all —
#: tokens are lowercase letter runs).
_VENUE_STOPWORDS = frozenset({"of", "the", "and", "de", "la"})

#: A venue token shorter than this is dropped ("J", "E" in "Phys Rev E" — dropped on both sides,
#: so the match still works).
_VENUE_TOKEN_MIN_CHARS = 2

#: Year tolerance of the acceptance rule (preprint vs published).
YEAR_TOLERANCE = 1


def _strip_accents(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def normalize_surname(name: str) -> str:
    """A normalized surname for comparison: NFKD, accents stripped, case-folded, hyphens and
    apostrophes removed (``"O'Brien"`` -> ``"obrien"``, ``"Smith-Jones"`` -> ``"smithjones"``,
    ``"Müller"`` -> ``"muller"``)."""
    folded = _strip_accents(name).casefold()
    return folded.replace("-", "").replace("'", "").replace(chr(0x2019), "")


def surname_of(name: str) -> str:
    """The normalized surname of a full author name: the last whitespace token (comma forms
    "Hubel, D. H." are already split by the callers), normalized with :func:`normalize_surname`."""
    tokens = name.split()
    if not tokens:
        return ""
    return normalize_surname(tokens[-1])


def normalize_number(value: str | None) -> str:
    """The numeric part of a volume or page, leading zeros stripped (``"041"`` -> ``"41"``);
    ``""`` when the value carries no digit."""
    if not value:
        return ""
    digits = _NON_DIGIT_RE.sub("", value)
    return digits.lstrip("0") or ""


def first_page_of(page: str | None) -> str:
    """The first number of a page range: ``"106-154"`` -> ``"106"``, Crossref's ``"41-41"`` ->
    ``"41"`` (the first number of the range, numeric-normalized)."""
    if not page:
        return ""
    first = _RANGE_SPLIT_RE.split(page)[0]
    return normalize_number(first)


def venue_tokens(venue: str | None) -> list[str]:
    """The comparison tokens of a venue name: NFKD, parentheticals such as ``"(London)"``
    stripped, lowercase letter runs of at least :data:`_VENUE_TOKEN_MIN_CHARS` characters, minus
    the stopwords :data:`_VENUE_STOPWORDS`."""
    if not venue:
        return []
    text = _strip_accents(venue)
    text = re.sub(r"\([^)]*\)", " ", text)
    return [
        token
        for token in re.findall(r"[a-z]+", text.casefold())
        if len(token) >= _VENUE_TOKEN_MIN_CHARS and token not in _VENUE_STOPWORDS
    ]


def _ordered_prefix_match(written: list[str], candidate: list[str]) -> bool:
    """Whether every written token, in order, prefix-matches a candidate token that comes after
    the previous match ("j physiol" vs "journal physiology": ``j``~``journal``,
    ``physiol``~``physiology``; "brain res" vs "experimental brain research" also passes —
    ``brain``~``brain``, ``res``~``research``)."""
    index = 0
    for token in written:
        while index < len(candidate) and not (
            candidate[index].startswith(token) or token.startswith(candidate[index])
        ):
            index += 1
        if index >= len(candidate):
            return False
        index += 1
    return True


def venue_compatible(written: str | None, containers: Sequence[str]) -> bool:
    """Whether the written venue is compatible with one of the candidate's container titles
    (``containers`` holds the full names and the short titles / ISO abbreviations): the token
    lists are equal, or the written tokens are in order prefixes of the candidate's tokens. A
    missing candidate venue (empty token list everywhere) is **not** compatible."""
    written_tokens = venue_tokens(written)
    if not written_tokens:
        return False
    for container in containers:
        candidate_tokens = venue_tokens(container)
        if not candidate_tokens:
            continue
        if written_tokens == candidate_tokens:
            return True
        if _ordered_prefix_match(written_tokens, candidate_tokens):
            return True
    return False


@dataclass(frozen=True)
class CitationKey:
    """The citation details a raw reference was cited with (the "key" it is matched by)."""

    first_surname: str
    """Normalized surname of the first written author."""
    surnames: tuple[str, ...]
    """Normalized surnames of **all** written authors (the relaxed rule accepts any of them)."""
    year: int
    venue: str
    volume: str | None = None
    first_page: str | None = None


def citation_key(
    *,
    first_author: str | None,
    authors: Sequence[str],
    year: int | None,
    venue: str | None,
    volume: str | None,
    first_page: str | None,
) -> CitationKey | None:
    """The usable :class:`CitationKey` of a raw reference, or ``None`` when it is not usable:
    it needs a first-author surname, a year, a venue, and a volume or a first page. The
    surnames of *all* written authors are kept (the relaxed rule accepts any of them)."""
    surnames = tuple(s for s in (surname_of(name) for name in authors) if s)
    if not surnames and first_author:
        surnames = (surname_of(first_author),)
    first = surnames[0] if surnames else ""
    if not first or year is None or not (venue or "").strip():
        return None
    if not normalize_number(volume) and not first_page_of(first_page):
        return None
    return CitationKey(
        first_surname=first,
        surnames=surnames,
        year=year,
        venue=venue or "",
        volume=volume,
        first_page=first_page,
    )


class CitationCandidate(BaseModel):
    """One candidate work as a source reported it, in the shape the acceptance rule needs."""

    model_config = ConfigDict(frozen=True)

    source: str
    """``"pubmed"`` / ``"crossref"`` (the :class:`~paperz.contracts.domain.SourceName` value)."""
    doi: str | None = None
    pmid: str | None = None
    title: str | None = None
    year: int | None = None
    surnames: tuple[str, ...] = ()
    """Normalized author surnames in the candidate's order (the first entry is its first author)."""
    volume: str | None = None
    first_page: str | None = None
    containers: tuple[str, ...] = ()
    """Container titles: full names and short titles / ISO abbreviations."""
    score: float | None = None
    """The source's own relevance score. Carried for reporting only — never part of the rule."""


def _number_equal(
    written: str | None, candidate: str | None, *, first_of_range: bool = False
) -> bool:
    """Numeric equality of a written volume/page against the candidate's, both normalized
    (leading zeros stripped; a range compares by its first number). Empty on either side is
    not equal."""
    if not written or not candidate:
        return False
    left = first_page_of(written) if first_of_range else normalize_number(written)
    right = first_page_of(candidate) if first_of_range else normalize_number(candidate)
    return bool(left) and bool(right) and left == right


def strict_match(key: CitationKey, candidate: CitationCandidate) -> bool:
    """The strict rule: first-author surname equal AND |Δyear| ≤ :data:`YEAR_TOLERANCE` AND
    (volume equal OR first page equal) AND venue compatible."""
    if not candidate.surnames or candidate.surnames[0] != key.first_surname:
        return False
    if candidate.year is None or abs(key.year - candidate.year) > YEAR_TOLERANCE:
        return False
    volume_ok = _number_equal(key.volume, candidate.volume, first_of_range=True)
    page_ok = _number_equal(key.first_page, candidate.first_page, first_of_range=True)
    if not (volume_ok or page_ok):
        return False
    return venue_compatible(key.venue, candidate.containers)


def relaxed_match(key: CitationKey, candidate: CitationCandidate) -> bool:
    """The relaxed rule for GROBID author-order errors: the candidate's first author is any
    written author AND volume AND first page are both equal AND the venue is compatible AND
    |Δyear| ≤ :data:`YEAR_TOLERANCE`."""
    if not candidate.surnames or candidate.surnames[0] not in key.surnames:
        return False
    if candidate.year is None or abs(key.year - candidate.year) > YEAR_TOLERANCE:
        return False
    if not _number_equal(key.volume, candidate.volume, first_of_range=True):
        return False
    if not _number_equal(key.first_page, candidate.first_page, first_of_range=True):
        return False
    return venue_compatible(key.venue, candidate.containers)


def accept(key: CitationKey, candidates: Sequence[CitationCandidate]) -> CitationCandidate | None:
    """The first candidate in rank order that passes the rule (strict or relaxed), or ``None``.
    The candidates' order is the source's relevance order; the score is never consulted."""
    for candidate in candidates:
        if strict_match(key, candidate) or relaxed_match(key, candidate):
            return candidate
    return None


def build_bibliographic_query(
    *,
    authors: Sequence[str],
    year: int | None,
    title: str | None,
    venue: str | None,
    volume: str | None,
    first_page: str | None,
    last_page: str | None,
) -> str:
    """The ``query.bibliographic`` string for a reference as written, with volume and pages:
    ``Authors (Year). Title. Venue, volume, first-last``."""
    parts: list[str] = []
    if authors:
        parts.append(", ".join(authors))
    if year is not None:
        parts.append(f"({year})")
    if title:
        parts.append(title)
    if venue:
        parts.append(venue)
    tail: list[str] = []
    if volume:
        tail.append(volume)
    if first_page:
        pages = first_page
        if last_page and last_page != first_page:
            pages = f"{first_page}{chr(0x2013)}{last_page}"
        tail.append(pages)
    query = " ".join(parts)
    if tail:
        query = (query + " " if query else "") + ", ".join(tail)
    return query
