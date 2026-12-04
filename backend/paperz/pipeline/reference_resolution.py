"""Resolving a paper's unresolved (raw) citations by title search (design §6.4 step 3; the PR
"resolve unresolved references" round).

S2's reference lists contain entries **without any paper id** whose "title" is not a title at all
(sentence fragments of the citing paper, e.g. BERT's S2 list carries "We provide examples of
the pre-training tasks in the following" and "2016) rather than the standard relu, following
OpenAI GPT. ..."), and legitimate references S2 simply does not know (e.g. "Corpus of linguistic
acceptability. (2018)", or the whole reference list of a review S2 lacks). GROBID adds raw
citations of its own. This module gives both a way to become resolved edges:

1. **Junk filter** (:func:`is_plausible_reference_title`): S2 reference entries *without ids*
   whose title fails the plausibility heuristic are never stored as citations (the resolve step
   applies it). Entries **with ids are never dropped**, whatever their title looks like.
2. **Title-search resolution** (:func:`resolve_raw_references`), run by the parse step at the end
   of a successful parse (reprocessing the ``parse`` step re-runs it — that is the way to run the
   resolution on already-parsed papers; no separate endpoint). For every raw citation
   (``cited_id IS NULL``) with a usable title — taken from the parsed document's reference when
   the raw string contains its title, else extracted from the raw string heuristically — the
   pass first tries the local dedup (:func:`~paperz.pipeline.dedup.find_existing`, no network;
   this is what finds a cited paper that is already in the library), then queries
   ``GET /graph/v1/paper/search/match?query=<title>`` on S2
   (:meth:`~paperz.sources.semantic_scholar.SemanticScholarClient.search_match`, the single best
   match; 404 = no match), and when S2 has no confident match, Crossref
   ``query.bibliographic`` (:meth:`~paperz.sources.crossref.CrossrefClient.search_bibliographic`).
   All searches go through the existing source clients, so the S2 AIMD rate limiter and the
   per-source circuit breaker apply; search results are cached in ``external_cache`` under
   ``refsearch:<source>:<canonical title>`` (including negative results).

   A candidate is accepted only on a **confident match** (:func:`is_confident_match`): the
   titles are essentially the same title (:func:`~paperz.pipeline.references.titles_equivalent`
   — canonical equality, subtitle truncation before a ``:``/`` - ``, or canonical similarity
   >= :data:`SEARCH_TITLE_SIMILARITY`; a strict superset title such as "X in French"/"X (v2)" is
   a different work and never matches) AND year within ±1 when both years are known AND
   first-author surname equal when both are known. On a match the cited paper is
   found-or-created through the dedup/upsert helpers
   (:func:`~paperz.pipeline.dedup.find_existing`, :func:`~paperz.pipeline.upsert.upsert_paper`)
   and ``cited_id`` is set on the raw citation; if an edge to that paper already exists, the raw
   citation is **merged into it** (sources unioned, contexts deduplicated by sentence, the raw
   row deleted) — never are two citations created to the same cited paper.

   The pass is bounded: at most :data:`MAX_SEARCHES_PER_PAPER` source queries per paper
   (counting S2 and Crossref queries alike); past the cap the remaining references stay raw.
   Source unavailability (:class:`~paperz.contracts.sources.SourceUnavailable`, e.g. an open
   breaker) never fails the step: the pass stops searching, leaves the remaining references raw
   (they are retried on the next reprocess), and records what happened in
   :class:`ResolutionStats`. Re-running is idempotent: resolved edges are no longer raw, and
   re-parsing matches the GROBID references onto them by title, so nothing is duplicated.

   R1: a raw citation that **stays raw** keeps its structured fields (``citations.raw_*``) and
   gains the title/year/first author this pass recovered where the columns are still NULL
   (:func:`_keep_raw_fields`) — resolved rows keep whatever was stored (the fields are ignored
   for them).
"""

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.repos import CachedResponse, CacheRepo
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourceClient,
    SourceError,
    SourcePaper,
    SourceUnavailable,
    TitleMatchSource,
)
from paperz.core.http import utcnow
from paperz.core.ratelimit import CACHE_TTL_S
from paperz.models.papers import Citation, Paper
from paperz.pipeline.citation_keys import author_surname
from paperz.pipeline.dedup import find_existing
from paperz.pipeline.references import (
    author_list_names,
    canonical_title,
    context_elements,
    display_authors,
    looks_like_author_list,
    title_similarity,
    titles_equivalent,
)
from paperz.pipeline.upsert import upsert_paper

__all__ = [
    "MAX_SEARCHES_PER_PAPER",
    "MAX_SEARCHES_SEED_PAPER",
    "SEARCH_TITLE_SIMILARITY",
    "SEARCH_YEAR_TOLERANCE",
    "SEARCH_YEAR_TOLERANCE_SAME_AUTHOR",
    "RawReferenceFields",
    "ResolutionStats",
    "extract_url",
    "is_confident_match",
    "is_plausible_reference_title",
    "parse_raw_reference",
    "resolve_raw_references",
]

logger = logging.getLogger(__name__)

#: Hard cap on source queries (S2 match + Crossref search together) per paper per pass.
MAX_SEARCHES_PER_PAPER = 60

#: The cap for a paper the user added (queue depth 0): its references matter most (they are the
#: ones explored), and a recent paper may have most of its ~100+ references only in its PDF, each
#: costing up to two searches (S2, then Crossref). Searches are rate-limited and free.
MAX_SEARCHES_SEED_PAPER = 240

#: Exact (canonical) titles at least this long are trusted even when the first-author surnames
#: differ, as long as the years agree (both known, within ±1): GROBID often mangles author lists
#: ("Anne Lisa, Oliver Hendricks, ..." for Lisa Anne Hendricks et al.).
EXACT_TITLE_MIN_WORDS = 6

#: A search candidate's title must be *essentially the same title* as the raw reference's —
#: :func:`~paperz.pipeline.references.titles_equivalent` (canonical equality, subtitle
#: truncation before a ``:``/`` - ``, or canonical similarity >= 0.9 for OCR/typo slack; a strict
#: superset title like "X in French" or "X (v2)" is a different work and never matches).
SEARCH_TITLE_SIMILARITY = 0.9

#: Preprint vs published: candidate and reference years may differ by one.
SEARCH_YEAR_TOLERANCE = 1

#: When the first-author surnames are known on both sides and agree, and the title is specific
#: (at least :data:`SAME_AUTHOR_MIN_TITLE_WORDS` words, essentially the same on both sides), a
#: wider year gap is accepted: reference strings often carry a wrong year (BERT cites Mikolov et
#: al.'s 2013 NIPS paper as 2009).
SEARCH_YEAR_TOLERANCE_SAME_AUTHOR = 5
SAME_AUTHOR_MIN_TITLE_WORDS = 5

#: A trailing ``(YYYY)`` the resolve step appends to S2 id-less references.
_TRAILING_YEAR_RE = re.compile(r"[.\s]*\((?:1[89]|20)\d\d\)[.\s]*$")

#: ``external_cache`` key prefix for cached search results (keys hold the canonical title only —
#: never a secret, design §13.1).
CACHE_KEY_PREFIX = "refsearch"

# --- junk filter ---------------------------------------------------------------

#: Backstop limits: a real title is rarely longer than this.
_MAX_TITLE_CHARS = 300
_MAX_TITLE_WORDS = 30

#: Typical body-text phrases that betray a sentence fragment rather than a reference title
#: (S2's id-less "references" are often fragments of the citing paper). Each pattern is an
#: independent junk *signal* — see :func:`is_plausible_reference_title`.
_BODY_PHRASE_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\bwe\b",  # "We provide examples of ..."
        r"\bour\b",  # "our model", "our experiments"
        r"\bthe\s+following\b",
        r"\bthis\s+(paper|work|study|section|chapter)\b",
        r"\bin\s+this\s+(paper|work|study|section)\b",
        r"\bas\s+(shown|described|illustrated|discussed|mentioned)\s+(in|above|below|earlier)\b",
        r"\bfor\s+example\b",
        r"\be\.g\b",
        r"\bi\.e\b",
        r"\bsee\s+(fig(ure)?|table|section|appendix|supplement)\b",
        r"\b(fig(ure)?|table|section|appendix|supplement)\s*\d+\b",
        r"\bin\s+(the\s+)?(appendix|supplement)\b",
        r"\bet\s+al\.",
        r"\bhttps?://\S+",
        r"\.\.\.",
    )
)

#: An internal sentence break (a period followed by a capital/digit) — titles do not contain
#: sentences; fragments of the citing paper do ("... following OpenAI GPT. The training ...").
_INTERNAL_SENTENCE_RE = re.compile(r"\.\s+(?=[A-Z0-9])")

#: A title ends title-like: the last word is not one of these sentence-ish lowercase words
#: ("... in the following", "... and", "... which" are fragments, not titles).
_TRAILING_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "eg",
        "et",
        "following",
        "for",
        "from",
        "he",
        "her",
        "his",
        "i",
        "ie",
        "if",
        "in",
        "is",
        "it",
        "its",
        "nor",
        "not",
        "of",
        "on",
        "or",
        "our",
        "she",
        "so",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "via",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
    }
)

_OPENING_BRACKET_RE = re.compile(r"^[\(\[\{\u2018\u201c\"']")
_LEADING_DIGITS_RE = re.compile(r"^(\d+)(.*)$", re.DOTALL)


def _junk_signals(text: str) -> int:
    """How many independent junk signals ``text`` carries (see
    :func:`is_plausible_reference_title`): the start shape (lowercase start, opening
    bracket/quote, digit-only first token), each distinct body-phrase marker that hits, the
    ending shape (trailing stopword / comma / semicolon), and an internal sentence break."""
    signals = 0
    if text[0].islower() or _OPENING_BRACKET_RE.match(text):
        signals += 1
    digit_run = _LEADING_DIGITS_RE.match(text)
    if digit_run is not None and not digit_run.group(2)[:1].isalpha():
        # A leading digit run not followed by a letter: "2016) rather than ..." is a year
        # fragment; "3D convolutional ..." is not (the token is alphanumeric).
        signals += 1
    signals += sum(1 for pattern in _BODY_PHRASE_RES if pattern.search(text))
    words = text.split()
    last_word = re.sub(r"[^a-z0-9]+$", "", words[-1].lower())
    if text[-1] in ",;" or last_word in _TRAILING_STOPWORDS:
        signals += 1
    if _INTERNAL_SENTENCE_RE.search(text):
        signals += 1
    return signals


#: A title needs at least this many independent junk signals before it is dropped as a
#: fragment: one signal alone can occur in a real title ("Do we need hundreds of classifiers
#: to solve real world problems" contains "we").
MIN_JUNK_SIGNALS = 2


def is_plausible_reference_title(title: str | None) -> bool:
    """Whether ``title`` looks like a reference *title* rather than a sentence fragment of the
    citing paper (S2's id-less reference entries are often exactly that).

    Heuristic — a title is **implausible** when it is empty or over-length (more than
    :data:`_MAX_TITLE_CHARS` chars / :data:`_MAX_TITLE_WORDS` words — body text, not a title),
    or when it carries at least :data:`MIN_JUNK_SIGNALS` independent junk signals
    (:func:`_junk_signals`): a non-title start shape (lowercase start, opening bracket/quote,
    digit-only first token such as ``2016)`` — ``3D ...`` survives because its first token
    contains a letter), distinct body-phrase markers ("we", "our", "the following",
    "for example", "e.g.", "see fig. 3", "in the appendix", "et al.", URLs, "..."), a
    non-title ending (trailing stopword like "... following" or a trailing comma/semicolon),
    or an internal sentence break (". The ...").

    Requiring >= 2 signals keeps real titles that happen to contain one body word (e.g. "Do we
    need hundreds of classifiers to solve real world problems"); the S2 fragments of the BERT
    list trip several ("We provide examples of ... in the following": "we" + "the following" +
    trailing stopword; "2016) rather than ... GPT. The training loss ...": digit-only start +
    internal sentence break).

    Only ever applied to reference entries **without ids**; entries with ids are kept whatever
    their title looks like. Best-effort by design: a real title that happens to trip two
    signals is lost only when S2 gave it no id, and a fragment that slips through stays a raw
    citation (it is never matched to a wrong paper — see :func:`is_confident_match`).
    """
    if title is None:
        return False
    text = title.strip()
    if not text or len(text) > _MAX_TITLE_CHARS:
        return False
    if len(text.split()) > _MAX_TITLE_WORDS:
        return False
    return _junk_signals(text) < MIN_JUNK_SIGNALS


# --- raw reference parsing ------------------------------------------------------

_YEAR_PAREN_RE = re.compile(r"\((?:19|20)\d{2}\)")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_SEGMENT_SPLIT_RE = re.compile(r"(?<=\.)\s+")
_AUTHORISH_RE = re.compile(r"^[A-Z][^,]+,\s*[A-Z]\.?$")
_MIN_TITLE_WORDS = 2
_MIN_TITLE_CHARS = 10
#: Segments that name a venue, not a title ("Conference on Computer Vision and Pattern
#: Recognition (CVPR)", "Transactions on Machine Learning Research"): never picked as the title.
_VENUE_RE = re.compile(
    r"\b(?:conference|proceedings|journal|transactions|workshop|symposium|annual meeting|"
    r"advances in neural information processing|preprint)\b|\([A-Z][A-Za-z]{1,9}\)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RawReferenceFields:
    """The fields a raw citation string yields, best-effort."""

    title: str | None = None
    year: int | None = None
    first_author: str | None = None

    @property
    def surname(self) -> str | None:
        return author_surname(self.first_author) if self.first_author else None


def parse_raw_reference(raw: str) -> RawReferenceFields:
    """Extract ``(title, year, first_author)`` from a raw reference string, best-effort.

    Handles the shapes the resolve and parse steps write — ``"Authors. Title. (Year). Venue."``,
    ``"Doe, J. Title. Venue 1:1, 2019."``, ``"Authors (2019). Title. Venue."``: the year is the
    first parenthesized 19xx/20xx (else the last standalone one); the text is split into
    period-separated segments; the title is the longest segment that is plausible as a title
    and not an author list; the first author is the first comma-chunk of the leading
    author-like segments. Returns all-``None`` fields when nothing usable is found.

    Sprint 4 (T42): a segment that is an **author list** (e.g. "Bradley Efron, Robert J
    Tibshirani" — see :func:`~paperz.pipeline.references.looks_like_author_list`) is never the
    title and never the search query; when no real title segment exists, the first name of the
    author list becomes the ``first_author`` instead, so the names are kept as authors.
    """
    text = " ".join(raw.split())
    if not text:
        return RawReferenceFields()
    year: int | None = None
    paren = _YEAR_PAREN_RE.search(text)
    if paren is not None:
        year = int(paren.group(0)[1:-1])
    else:
        years = _YEAR_RE.findall(text)
        if years:
            year = int(years[-1])
    stripped = _YEAR_PAREN_RE.sub(" ", text)
    stripped = _YEAR_RE.sub(" ", stripped)
    segments = [seg.strip(" .,:;") for seg in _SEGMENT_SPLIT_RE.split(stripped)]
    segments = [seg for seg in segments if seg]
    title: str | None = None
    title_index = -1
    best = 0
    author_list_segment: str | None = None
    for index, segment in enumerate(segments):
        if (
            segment.count(",") >= 2
            or _AUTHORISH_RE.match(segment)
            or looks_like_author_list(segment)
        ):
            # an author list, not a title — remembered for the first_author fallback below
            if author_list_segment is None:
                author_list_segment = segment
            continue
        if _VENUE_RE.search(segment):
            continue  # a venue, not a title
        if (
            len(segment) >= _MIN_TITLE_CHARS
            and len(segment.split()) >= _MIN_TITLE_WORDS
            and is_plausible_reference_title(segment)
            and len(segment) > best
        ):
            title, title_index, best = segment, index, len(segment)
    first_author: str | None = None
    if title_index > 0:
        # The segments before the title are the author list; its first entry names the first
        # author ("Tomas Mikolov, Kai Chen, ..." -> "Tomas Mikolov"; "Doe, J." -> "Doe").
        author_segment = next((s for s in segments[:title_index] if s), None)
        if author_segment is not None:
            first_author = author_segment.split(",")[0].strip() or None
    elif author_list_segment is not None:
        # No title at all, only an author list ("Bradley Efron, Robert J Tibshirani (1993)"):
        # keep the names as authors — the first name becomes the first author.
        names = author_list_names(author_list_segment)
        first_author = names[0] if names else author_list_segment.split(",")[0].strip() or None
    return RawReferenceFields(title=title, year=year, first_author=first_author)


#: An http(s) URL inside a raw reference string (trailing punctuation is stripped).
_URL_RE = re.compile(r"https?://[^\s<>\"'\[\]()]+")


def extract_url(raw: str) -> str | None:
    """The first http(s) URL in a raw reference string (R1), with trailing sentence punctuation
    (``.``, ``,``, ``;``, ``:``) stripped — e.g. ``"See https://doi.org/10.1/x."`` yields
    ``"https://doi.org/10.1/x"``. ``None`` when the string carries no http(s) URL."""
    match = _URL_RE.search(raw)
    if match is None:
        return None
    return match.group(0).rstrip(".,;:") or None


def _keep_raw_fields(edge: Citation, fields: RawReferenceFields) -> None:
    """R1: a raw citation that **stays raw** keeps its structured fields — and gains the ones the
    current pass recovered (the parsed document's precise title/year/first author via
    :func:`_fields_for_edge`) where the row's ``raw_*`` columns are still NULL. A plausible title
    only: a junk-looking extraction must not become the reference's displayed title."""
    if (
        edge.raw_title is None
        and fields.title is not None
        and is_plausible_reference_title(fields.title)
    ):
        edge.raw_title = fields.title
    if edge.raw_year is None:
        edge.raw_year = fields.year
    if edge.raw_authors is None and fields.first_author is not None:
        edge.raw_authors = display_authors([fields.first_author])


def _fields_for_edge(edge: Citation, doc: ParsedDocument | None) -> RawReferenceFields:
    """The search fields of one raw citation: from the parsed document's reference whose title
    the raw string contains (precise — GROBID parsed it), else from the raw string itself.

    A parsed reference whose title is an author list (T42) is skipped: its names are not a
    title, so the raw string's own parsing decides the fields (and keeps the names as authors).
    """
    raw = edge.raw_reference or ""
    if doc is not None and raw:
        craw = canonical_title(raw)
        if len(craw) >= 8:
            for ref in doc.references:
                if not ref.title or looks_like_author_list(ref.title):
                    continue
                ctitle = canonical_title(ref.title)
                if len(ctitle) >= 8 and (ctitle in craw or craw in ctitle):
                    return RawReferenceFields(
                        title=ref.title,
                        year=ref.year,
                        first_author=ref.authors[0] if ref.authors else None,
                    )
    return parse_raw_reference(raw)


# --- confident-match rule --------------------------------------------------------


def _titles_match(a: str, b: str) -> bool:
    """Search-candidate title match: the strict :func:`titles_equivalent` rule — a candidate may
    only resolve a raw reference when the titles are essentially the same title. A strict
    superset ("X in French", "X (v2)", "X: a reply") is a different work and never matches,
    whatever the similarity; the safe slack is punctuation/case/``&``, subtitle truncation
    before a ``:``/`` - ``, and small OCR/typo differences (canonical similarity >= 0.9)."""
    return titles_equivalent(a, b)


def is_confident_match(candidate: SourcePaper, fields: RawReferenceFields) -> bool:
    """Whether a search ``candidate`` is confidently the paper the raw reference points to:

    - the titles are essentially the same (:func:`_titles_match` ->
      :func:`~paperz.pipeline.references.titles_equivalent`), AND
    - the first-author surnames are equal when both are known, AND
    - the years are within ±:data:`SEARCH_YEAR_TOLERANCE` when both are known — widened to
      ±:data:`SEARCH_YEAR_TOLERANCE_SAME_AUTHOR` when the surnames are known and agree and the
      title has at least :data:`SAME_AUTHOR_MIN_TITLE_WORDS` words.
    """
    if not candidate.title or not fields.title:
        return False
    if not _titles_match(fields.title, candidate.title):
        return False
    candidate_surname = author_surname(candidate.authors[0].name) if candidate.authors else None
    if fields.surname is not None and candidate_surname is not None:
        if candidate_surname != fields.surname:
            return _exact_long_title_same_year(candidate, fields)
        specific = len(canonical_title(fields.title).split()) >= SAME_AUTHOR_MIN_TITLE_WORDS
        tolerance = SEARCH_YEAR_TOLERANCE_SAME_AUTHOR if specific else SEARCH_YEAR_TOLERANCE
    else:
        tolerance = SEARCH_YEAR_TOLERANCE
    return not (
        fields.year is not None
        and candidate.year is not None
        and abs(fields.year - candidate.year) > tolerance
    )


def _exact_long_title_same_year(candidate: SourcePaper, fields: RawReferenceFields) -> bool:
    """The first-author check failed: still accept when the canonical titles are identical, the
    title has at least :data:`EXACT_TITLE_MIN_WORDS` words, and both years are known and within
    ±:data:`SEARCH_YEAR_TOLERANCE` (a mangled author list, not a different paper)."""
    assert candidate.title is not None and fields.title is not None
    exact = canonical_title(candidate.title) == canonical_title(fields.title)
    long_enough = len(canonical_title(fields.title).split()) >= EXACT_TITLE_MIN_WORDS
    years_agree = (
        fields.year is not None
        and candidate.year is not None
        and abs(fields.year - candidate.year) <= SEARCH_YEAR_TOLERANCE
    )
    return exact and long_enough and years_agree


# --- stats -----------------------------------------------------------------------


@dataclass
class ResolutionStats:
    """What :func:`resolve_raw_references` did (logged by the parse step)."""

    raw: int = 0
    """Raw citations considered."""
    resolved: int = 0
    """Raw citations that got a ``cited_id`` (newly resolved edges)."""
    merged_into_existing: int = 0
    """Raw citations folded into an already-resolved edge to the same paper (row deleted)."""
    local_matches: int = 0
    """Of the resolved, how many the local dedup found without any network call."""
    skipped_no_title: int = 0
    """Raw citations without a usable (plausible) title — left raw."""
    skipped_self: int = 0
    """Matches pointing at the citing paper itself — left raw."""
    left_unresolved: int = 0
    """Searched but no confident match — left raw."""
    searches: int = 0
    """Source queries issued (S2 match + Crossref search)."""
    capped: bool = False
    """The search cap stopped the pass while resolvable references remained."""
    sources_unavailable: list[str] = field(default_factory=list)
    """Sources that raised ``SourceUnavailable`` during the pass."""
    junk_removed: int = 0
    """S2-only raw citations whose title fails the junk filter, deleted (see
    :func:`_is_stored_s2_junk`)."""


def _is_stored_s2_junk(edge: Citation) -> bool:
    """Whether a raw citation is an S2 id-less "reference" the resolve step's junk filter would
    now reject: S2 is its only source and its title (the raw text without the ``(YYYY)`` suffix
    the resolve step appends) fails :func:`is_plausible_reference_title`."""
    if edge.cited_id is not None or set(edge.sources or []) != {SourceName.S2.value}:
        return False
    title = _TRAILING_YEAR_RE.sub("", edge.raw_reference or "").strip()
    return bool(title) and not is_plausible_reference_title(title)


# --- cached search ---------------------------------------------------------------


def _search_cache_key(source: SourceName, query: str) -> str:
    return f"{CACHE_KEY_PREFIX}:{source.value}:{canonical_title(query)}"


async def _peek_search_cache(
    cache: CacheRepo | None, source: SourceName, query: str
) -> tuple[Any, bool]:
    """Peek the resolver-level search cache (``external_cache``, key
    ``refsearch:<source>:<canonical title>``). Returns ``(decoded payload, hit)`` — the payload
    is ``None`` (negative-cached no-match), a paper dict, or a list of paper dicts."""
    if cache is None:
        return None, False
    cached = await cache.get(_search_cache_key(source, query))
    if cached is None:
        return None, False
    return json.loads(cached.body), True


async def _store_search_cache(
    cache: CacheRepo | None, source: SourceName, query: str, body: str
) -> None:
    """Store one search answer (including negative ones) under the readable key. Only called
    after a *successful* source answer — an unavailable source is never cached."""
    if cache is None:
        return
    await cache.set(
        _search_cache_key(source, query),
        CachedResponse(status=200, body=body, content_type="application/json", fetched_at=utcnow()),
        ttl_s=CACHE_TTL_S[source],
    )


def _encode_paper(paper: SourcePaper | None) -> str:
    return "null" if paper is None else json.dumps(paper.model_dump(mode="json"))


def _decode_paper(payload: Any) -> SourcePaper | None:
    return None if payload is None else SourcePaper.model_validate(payload)


# --- the pass --------------------------------------------------------------------


async def resolve_raw_references(
    session: AsyncSession,
    *,
    citing: Paper,
    clients: Mapping[SourceName, SourceClient],
    doc: ParsedDocument | None = None,
    depth: int = 0,
    cache: CacheRepo | None = None,
    max_searches: int = MAX_SEARCHES_PER_PAPER,
) -> ResolutionStats:
    """Resolve the citing paper's raw citations (``cited_id IS NULL``) by title search — see the
    module docstring. Bounded to ``max_searches`` source queries; source unavailability stops the
    searching without raising (the remaining references stay raw and are retried on the next
    reprocess of the parse step). Never enqueues anything; the parse step owns that.

    ``doc`` is the parsed document of the current parse run (used to recover precise
    title/authors/year for GROBID-created raw edges); ``depth`` is the queue item's depth, used
    for newly created stubs' ``min_depth`` (mirroring the resolve step). Idempotent.
    """
    stats = ResolutionStats()
    s2 = clients.get(SourceName.S2)
    crossref = clients.get(SourceName.CROSSREF)
    # TitleMatchSource is a method-only runtime-checkable protocol (sprint 4 contract): check
    # isinstance, not hasattr — see paperz.contracts.sources.TitleMatchSource.
    if s2 is not None and not isinstance(s2, TitleMatchSource):
        s2 = None
    if crossref is not None and not hasattr(crossref, "search_bibliographic"):
        crossref = None

    edges = (
        (
            await session.execute(
                select(Citation)
                .where(Citation.citing_id == citing.id)
                .order_by(Citation.created_at, Citation.id)
            )
        )
        .scalars()
        .all()
    )
    raw_edges = []
    for e in edges:
        if e.cited_id is not None:
            continue
        if _is_stored_s2_junk(e):
            # Stored before the resolve step's junk filter existed: drop it the same way.
            await session.delete(e)
            stats.junk_removed += 1
            continue
        raw_edges.append(e)
    if stats.junk_removed:
        await session.flush()
    resolved_by_cited: dict[UUID, Citation] = {
        e.cited_id: e for e in edges if e.cited_id is not None
    }
    stats.raw = len(raw_edges)
    if not raw_edges:
        return stats

    for edge in raw_edges:
        fields = _fields_for_edge(edge, doc)
        if fields.title is None or not is_plausible_reference_title(fields.title):
            stats.skipped_no_title += 1
            _keep_raw_fields(edge, fields)
            continue

        # 0. Local dedup first — no network. find_existing's fuzzy rule needs title + first
        # author + year; without all three only an id match is possible and we have no ids.
        cited: Paper | None = None
        source_used: str | None = None
        if fields.title and fields.surname and fields.year is not None:
            local = SourcePaper(
                source=SourceName.REGEX_EXTRACTED,
                ids=ExternalIds(),
                title=fields.title,
                authors=[SourceAuthor(name=fields.first_author)] if fields.first_author else [],
                year=fields.year,
            )
            cited = await find_existing(session, local)
            if cited is not None:
                stats.local_matches += 1

        # 1./2. Title search: S2 search/match, then Crossref bibliographic.
        if cited is None:
            both_down = (
                "s2" in stats.sources_unavailable and "crossref" in stats.sources_unavailable
            )
            if stats.searches < max_searches and not both_down:
                candidate = await _search_title(
                    fields,
                    s2=s2,
                    crossref=crossref,
                    cache=cache,
                    stats=stats,
                    max_searches=max_searches,
                )
                if candidate is not None:
                    cited = await find_existing(session, candidate)
                    if cited is None:
                        result = await upsert_paper(session, candidate, discovered_from=citing.id)
                        cited = result.paper
                        if result.created:
                            # A brand-new stub sits at the depth it was discovered at.
                            cited.min_depth = depth + 1
                    source_used = candidate.source.value
            elif stats.searches >= max_searches:
                # The cap stopped us from searching this edge.
                stats.capped = True

        if cited is None:
            stats.left_unresolved += 1
            _keep_raw_fields(edge, fields)
            continue
        if cited.id == citing.id:
            stats.skipped_self += 1
            _keep_raw_fields(edge, fields)
            continue

        existing = resolved_by_cited.get(cited.id)
        if existing is not None and existing.id != edge.id:
            # Never two citations to the same cited paper: merge the raw edge into the existing
            # one (sources unioned, contexts deduplicated by sentence) and delete the raw row.
            union = set(existing.sources or []) | set(edge.sources or [])
            if source_used:
                union.add(source_used)
            existing.sources = sorted(union)
            elements = context_elements(existing.contexts)
            seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
            for element in context_elements(edge.contexts):
                if isinstance(element.get("sentence"), str) and element["sentence"] not in seen:
                    seen.add(element["sentence"])
                    elements.append(element)
            existing.contexts = elements
            await session.delete(edge)
            await session.flush()
            stats.merged_into_existing += 1
            continue

        edge.cited_id = cited.id
        if source_used:
            edge.sources = sorted(set(edge.sources or []) | {source_used})
        await session.flush()
        resolved_by_cited[cited.id] = edge
        stats.resolved += 1

    await session.flush()
    return stats


async def _search_title(
    fields: RawReferenceFields,
    *,
    s2: Any,
    crossref: Any,
    cache: CacheRepo | None,
    stats: ResolutionStats,
    max_searches: int,
) -> SourcePaper | None:
    """Query S2 ``search/match`` and (when S2 yields no confident match) Crossref, and return
    the best confident candidate — or ``None``. Cache hits are served from ``external_cache``
    and do **not** count against the search cap (only real source queries do). Updates ``stats``
    (search count, unavailable sources); raises nothing: ``SourceUnavailable`` marks the source
    down for the rest of the pass, other permanent ``SourceError``s are logged and skipped."""
    assert fields.title is not None
    title = fields.title
    scored: list[tuple[float, int, SourcePaper]] = []

    # --- S2 search/match -------------------------------------------------------------
    if s2 is not None and SourceName.S2.value not in stats.sources_unavailable:
        paper: SourcePaper | None = None
        payload, hit = await _peek_search_cache(cache, SourceName.S2, title)
        if hit:
            paper = _decode_paper(payload)
        elif stats.searches < max_searches:
            stats.searches += 1
            try:
                paper = await s2.search_match(title)
            except SourceUnavailable:
                logger.info("reference resolution: S2 unavailable; falling back to Crossref")
                stats.sources_unavailable.append(SourceName.S2.value)
            except SourceError as exc:
                logger.warning("reference resolution: S2 title search failed permanently: %s", exc)
            else:
                await _store_search_cache(cache, SourceName.S2, title, _encode_paper(paper))
        if paper is not None and is_confident_match(paper, fields):
            scored.append(
                (
                    title_similarity(canonical_title(title), canonical_title(paper.title or "")),
                    0,
                    paper,
                )
            )

    if scored:
        return max(scored, key=lambda c: (c[0], -c[1]))[2]

    # --- Crossref bibliographic search ------------------------------------------------
    if crossref is not None and SourceName.CROSSREF.value not in stats.sources_unavailable:
        papers: list[SourcePaper] = []
        payload, hit = await _peek_search_cache(cache, SourceName.CROSSREF, title)
        if hit:
            papers = [SourcePaper.model_validate(item) for item in payload]
        elif stats.searches < max_searches:
            stats.searches += 1
            try:
                papers = await crossref.search_bibliographic(title, rows=5)
            except SourceUnavailable:
                logger.info("reference resolution: Crossref unavailable; leaving references raw")
                stats.sources_unavailable.append(SourceName.CROSSREF.value)
            except SourceError as exc:
                logger.warning(
                    "reference resolution: Crossref title search failed permanently: %s", exc
                )
            else:
                await _store_search_cache(
                    cache,
                    SourceName.CROSSREF,
                    title,
                    json.dumps([p.model_dump(mode="json") for p in papers]),
                )
        for position, paper in enumerate(papers):
            if is_confident_match(paper, fields):
                scored.append(
                    (
                        title_similarity(
                            canonical_title(title), canonical_title(paper.title or "")
                        ),
                        position + 1,
                        paper,
                    )
                )
    if not scored:
        return None
    return max(scored, key=lambda c: (c[0], -c[1]))[2]
