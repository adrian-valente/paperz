"""Staging of a paper's raw (unresolved) citations, and the title-search machinery the
background ``reference-search`` job uses (follow-up round 2026-12-14; design §6.4 step 3 as
superseded).

S2's reference lists contain entries **without any paper id** whose "title" is not a title at all
(sentence fragments of the citing paper, e.g. BERT's S2 list carries "We provide examples of
the pre-training tasks in the following" and "2016) rather than the standard relu, following
OpenAI GPT. ..."), and legitimate references S2 simply does not know (e.g. "Corpus of linguistic
acceptability. (2018)", or the whole reference list of a review S2 lacks). GROBID adds raw
citations of its own. This module gives both a way to become resolved edges — **without any
title search at parse time**:

1. **Junk filter** (:func:`is_plausible_reference_title`): S2 reference entries *without ids*
   whose title fails the plausibility heuristic are never stored as citations (the resolve step
   applies it). Entries **with ids are never dropped**, whatever their title looks like.
2. **Parse-time staging** (:func:`stage_raw_references`), run by the parse step at the end of a
   successful parse (reprocessing the ``parse`` step re-runs it). For the citing paper's raw edges
   (``cited_id IS NULL``), in order:
   - the junk filter and the local dedup (:func:`~paperz.pipeline.dedup.find_existing`, no
     network; this is what finds a cited paper that is already in the library);
   - the **identifier stage** (:func:`resolve_edges_by_identifiers`): the identifiers written in
     the reference's link and text (:func:`~paperz.references.identifiers.extract_external_ids`)
     are looked up locally, then with **one** S2 ``get_papers`` batch for all remaining
     identifiers of the paper. An S2 record is accepted unless its title **contradicts** the
     written title (:func:`id_record_contradicts`); an id S2 does not know still links — to a
     reference created from the id plus the written fields, exactly like the GROBID ``idno``
     path. The existing link/merge rules apply unchanged (one edge per cited paper, merge into an
     existing edge, skip self-citations). S2 ``SourceUnavailable`` leaves the identifier edges raw
     and ``pending`` — the parse step never fails.
   - **classification** (:func:`classify_raw_edge`) of the edges still raw: a web reference
     (:func:`~paperz.references.web.is_web_reference`) → ``web``; no plausible title **but a
     usable citation key** (first-author surname + year + venue + volume or first page,
     :func:`edge_citation_key`) → ``pending``; a plausible title → ``pending``; otherwise →
     ``not_searchable``. Linked edges have ``search_status = NULL``.

   **No S2 ``search_match`` and no Crossref call happen here** — the searches moved to the
   background job.
3. **Title search** (:func:`search_title`), used only by the ``reference-search`` job
   (:mod:`paperz.queue.reference_search`), which works from the stored ``raw_*`` columns: S2
   ``search/match`` first, Crossref ``query.bibliographic`` **only when S2 answered** with no
   confident match (``SourceUnavailable`` stops the run instead — no silent Crossref fallback).
   Results are cached in ``external_cache`` under ``refsearch:<source>:<canonical title>``
   (including negative results); cache hits are free against the job's query budget.
4. **Citation-key match** (:func:`match_edges_by_key`, R3), also only in the background job: a raw
   edge with no plausible title but a usable citation key — and, "broad", also an edge whose title
   search ended without a confident match — is matched by NCBI ECitMatch (batched) with the found
   PMIDs checked through one esummary batch, then, for the misses, Crossref
   ``query.bibliographic`` with the reference as written (rows 3). The acceptance rule
   (:func:`paperz.references.citation_match.accept`: surname + year ±1 + volume-or-first-page +
   venue compatible; a relaxed variant for author-order errors) decides — a score is never enough.
   Accepted ids go through the identifier stage (one S2 batch per run) and are linked with the
   source recorded on the edge (``pubmed`` / ``crossref``).

   A candidate is accepted only on a **confident match** (:func:`is_confident_match`): the titles
   are essentially the same title (:func:`~paperz.pipeline.references.titles_equivalent`) AND
   year within ±1 when both years are known AND first-author surname equal when both are known.
   On a match the cited paper is found-or-created through the dedup/upsert helpers
   (:func:`~paperz.pipeline.dedup.find_existing`, :func:`~paperz.pipeline.upsert.upsert_paper`)
   and linked by :func:`link_citation_edge`; if an edge to that paper already exists, the raw
   citation is **merged into it** (sources unioned, contexts deduplicated by sentence, the raw
   row deleted) — never are two citations created to the same cited paper.

   A raw citation that **stays raw** keeps its structured fields (``citations.raw_*``) and
   gains the title/year/first author the current pass recovered where the columns are still NULL
   (:func:`_keep_raw_fields`) — resolved rows keep whatever was stored (the fields are ignored
   for them).
"""

import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.repos import CachedResponse, CacheRepo
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    SourceAuthor,
    SourceClient,
    SourceError,
    SourcePaper,
    SourceUnavailable,
    TitleMatchSource,
)
from paperz.core.http import utcnow
from paperz.core.ratelimit import CACHE_TTL_S
from paperz.models.enums import ReferenceSearchStatus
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
from paperz.references.citation_match import (
    CitationCandidate,
    CitationKey,
    accept,
    build_bibliographic_query,
    citation_key,
    surname_of,
)
from paperz.references.identifiers import extract_external_ids
from paperz.references.web import is_web_reference
from paperz.sources.pubmed import ECITMATCH_BATCH, EcitMatchCitation

__all__ = [
    "SEARCH_TITLE_SIMILARITY",
    "SEARCH_YEAR_TOLERANCE",
    "SEARCH_YEAR_TOLERANCE_SAME_AUTHOR",
    "BudgetExhausted",
    "CitationKey",
    "IdentifierStageStats",
    "KeyMatch",
    "RawReferenceFields",
    "ResolutionStats",
    "SearchBudget",
    "classify_raw_edge",
    "edge_citation_key",
    "edge_identifiers",
    "extract_url",
    "id_record_contradicts",
    "is_confident_match",
    "is_plausible_reference_title",
    "link_citation_edge",
    "parse_raw_reference",
    "resolve_edges_by_identifiers",
    "resolve_pairs_by_ids",
    "search_title",
    "stage_raw_references",
]

logger = logging.getLogger(__name__)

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
    """The fields a raw citation string (plus the edge's stored ``raw_*`` columns) yields,
    best-effort."""

    title: str | None = None
    year: int | None = None
    first_author: str | None = None
    authors: list[str] = field(default_factory=list)
    """All author names recoverable from the raw string (the relaxed citation-key rule accepts
    any of them as the candidate's first author)."""
    venue: str | None = None
    volume: str | None = None
    first_page: str | None = None
    last_page: str | None = None

    @property
    def surname(self) -> str | None:
        return author_surname(self.first_author) if self.first_author else None

    @property
    def surnames(self) -> tuple[str, ...]:
        """The normalized surnames of all recovered authors (see
        :func:`paperz.references.citation_match.surname_of`)."""
        return tuple(s for s in (surname_of(name) for name in self.authors) if s)

    @property
    def citation_key(self) -> CitationKey | None:
        """The usable citation key of the reference (first-author surname, year, venue, volume
        or first page) — see :func:`paperz.references.citation_match.citation_key`."""
        return citation_key(
            first_author=self.first_author,
            authors=self.authors,
            year=self.year,
            venue=self.venue,
            volume=self.volume,
            first_page=self.first_page,
        )


def parse_raw_reference(raw: str) -> RawReferenceFields:
    """Extract ``(title, year, first_author, authors)`` from a raw reference string, best-effort.

    Handles the shapes the resolve and parse steps write — ``"Authors. Title. (Year). Venue."``,
    ``"Doe, J. Title. Venue 1:1, 2019."``, ``"Authors (2019). Title. Venue."``: the year is the
    first parenthesized 19xx/20xx (else the last standalone one); the text is split into
    period-separated segments; the title is the longest segment that is plausible as a title
    and not an author list; the first author is the first comma-chunk of the leading
    author-like segments, and ``authors`` all names of that author list. Returns all-``None``
    fields when nothing usable is found.

    A segment that is an **author list** (e.g. "Bradley Efron, Robert J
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
    authors: list[str] = []
    if title_index > 0:
        # The segments before the title are the author list; its first entry names the first
        # author ("Tomas Mikolov, Kai Chen, ..." -> "Tomas Mikolov"; "Doe, J." -> "Doe").
        author_segment = next((s for s in segments[:title_index] if s), None)
        if author_segment is not None:
            first_author = author_segment.split(",")[0].strip() or None
            authors = author_list_names(author_segment) or [author_segment]
    elif author_list_segment is not None:
        # No title at all, only an author list ("Bradley Efron, Robert J Tibshirani (1993)"):
        # keep the names as authors — the first name becomes the first author.
        names = author_list_names(author_list_segment)
        first_author = names[0] if names else author_list_segment.split(",")[0].strip() or None
        authors = names
    return RawReferenceFields(title=title, year=year, first_author=first_author, authors=authors)


#: An http(s) URL inside a raw reference string (trailing punctuation is stripped).
_URL_RE = re.compile(r"https?://[^\s<>\"'\[\]()]+")


def extract_url(raw: str) -> str | None:
    """The first http(s) URL in a raw reference string, with trailing sentence punctuation
    (``.``, ``,``, ``;``, ``:``) stripped — e.g. ``"See https://doi.org/10.1/x."`` yields
    ``"https://doi.org/10.1/x"``. ``None`` when the string carries no http(s) URL."""
    match = _URL_RE.search(raw)
    if match is None:
        return None
    return match.group(0).rstrip(".,;:") or None


def _keep_raw_fields(edge: Citation, fields: RawReferenceFields) -> None:
    """A raw citation that **stays raw** keeps its structured fields — and gains the ones the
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

    A parsed reference whose title is an author list is skipped: its names are not a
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
                        authors=list(ref.authors),
                        venue=ref.venue,
                        volume=ref.volume,
                        first_page=ref.first_page,
                        last_page=ref.last_page,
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


# --- cached search (the background job's title searches) ------------------------------------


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


# --- raw-edge helpers shared by the parse staging and the background job -----------------


def edge_identifiers(edge: Citation) -> ExternalIds:
    """The external identifiers written in the raw edge's link (``raw_url``) and text
    (``raw_reference``, ``raw_venue``) — see
    :func:`paperz.references.identifiers.extract_external_ids`."""
    return extract_external_ids(edge.raw_url, edge.raw_reference, edge.raw_venue)


def edge_title(edge: Citation) -> str | None:
    """The raw edge's written title: the stored ``raw_title`` when present, else a title parsed
    from ``raw_reference``."""
    if edge.raw_title:
        return edge.raw_title
    return parse_raw_reference(edge.raw_reference or "").title


def edge_fields(edge: Citation) -> RawReferenceFields:
    """The search fields of a raw edge **from the stored ``raw_*`` columns only** (never a
    re-parse): the stored title/year/venue win, the authors are recovered from
    ``raw_reference`` when possible (else from the ``raw_authors`` display form), and the
    volume/page range come from the ``raw_volume`` / ``raw_first_page`` / ``raw_last_page``
    columns (migration 0024, filled by the parse step and the backfill devtool)."""
    fields = parse_raw_reference(edge.raw_reference or "")
    title = edge.raw_title if edge.raw_title is not None else fields.title
    year = edge.raw_year if edge.raw_year is not None else fields.year
    authors = fields.authors
    if not authors and edge.raw_authors:
        display = re.sub(r"\s*et\s+al\.?\s*$", "", edge.raw_authors, flags=re.IGNORECASE)
        authors = [name.strip() for name in display.split(",") if name.strip()]
    return RawReferenceFields(
        title=title,
        year=year,
        first_author=fields.first_author,
        authors=authors,
        venue=edge.raw_venue,
        volume=edge.raw_volume,
        first_page=edge.raw_first_page,
        last_page=edge.raw_last_page,
    )


def edge_citation_key(edge: Citation) -> CitationKey | None:
    """The usable citation key of a raw edge (first-author surname, year, venue, and a volume
    or a first page), built from the stored ``raw_*`` columns — ``None`` when the edge has no
    usable key."""
    return edge_fields(edge).citation_key


def id_record_contradicts(written_title: str | None, record_title: str | None) -> bool:
    """Whether an id-matched record's title **contradicts** the written title: both titles known
    and plausible, not essentially the same title
    (:func:`~paperz.pipeline.references.titles_equivalent`), and with a low similarity
    (< :data:`SEARCH_TITLE_SIMILARITY`). A non-plausible written title never blocks the id."""
    if not written_title or not record_title:
        return False
    if not is_plausible_reference_title(written_title) or not is_plausible_reference_title(
        record_title
    ):
        return False
    if titles_equivalent(written_title, record_title):
        return False
    return (
        title_similarity(canonical_title(written_title), canonical_title(record_title))
        < SEARCH_TITLE_SIMILARITY
    )


def classify_raw_edge(edge: Citation) -> ReferenceSearchStatus:
    """The search status of a raw edge that no stage could link: a **web reference** (its link is
    on a non-scholarly host and is not a PDF — :func:`~paperz.references.web.is_web_reference`, on
    the stored ``raw_url`` or the URL inside ``raw_reference``) → ``web``; a plausible title →
    ``pending`` (the background job title-searches it); no plausible title **but a usable citation
    key** (first-author surname + year + venue + volume or first page —
    :func:`edge_citation_key`) → ``pending`` as well (the job key-matches it); otherwise →
    ``not_searchable`` (neither a plausible title nor a key)."""
    url = edge.raw_url or (extract_url(edge.raw_reference or "") if edge.raw_reference else None)
    if url is not None and is_web_reference(url):
        return ReferenceSearchStatus.WEB
    title = edge_title(edge)
    if title and is_plausible_reference_title(title):
        return ReferenceSearchStatus.PENDING
    if edge_citation_key(edge) is not None:
        return ReferenceSearchStatus.PENDING
    return ReferenceSearchStatus.NOT_SEARCHABLE


async def link_citation_edge(
    session: AsyncSession,
    *,
    citing: Paper,
    edge: Citation,
    cited: Paper,
    source_used: str | None,
    resolved_by_cited: dict[UUID, Citation],
) -> str:
    """Link the raw ``edge`` to ``cited`` under the unchanged link/merge rules: skip
    self-citations (``"self"``); merge into an existing edge to the same cited paper — sources
    unioned, contexts deduplicated by sentence, the raw row deleted (``"merged"``); otherwise set
    ``cited_id``, clear ``search_status`` and add ``source_used`` to ``sources`` (``"linked"``).
    ``resolved_by_cited`` maps cited paper id → the citing paper's existing edge to it."""
    if cited.id == citing.id:
        return "self"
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
        return "merged"
    edge.cited_id = cited.id
    edge.search_status = None
    if source_used:
        edge.sources = sorted(set(edge.sources or []) | {source_used})
    await session.flush()
    resolved_by_cited[cited.id] = edge
    return "linked"


async def _resolved_by_cited(session: AsyncSession, citing_id: UUID) -> dict[UUID, Citation]:
    """{cited paper id: the citing paper's existing linked edge to it}."""
    rows = (
        (
            await session.execute(
                select(Citation).where(
                    Citation.citing_id == citing_id, Citation.cited_id.is_not(None)
                )
            )
        )
        .scalars()
        .all()
    )
    return {row.cited_id: row for row in rows if row.cited_id is not None}


# --- the identifier stage ----------------------------------------------------------------


@dataclass
class IdentifierStageStats:
    """What :func:`resolve_edges_by_identifiers` did."""

    linked: int = 0
    """Raw edges linked by identifier (local id hit or S2 batch record)."""
    merged_into_existing: int = 0
    self_skipped: int = 0
    stubs_from_unknown_ids: int = 0
    """Edges whose id S2 does not know: linked to a reference created from the id plus the
    written fields."""
    s2_unavailable: bool = False
    """S2 raised ``SourceUnavailable``: the remaining edges stay raw and pending; the stage
    stops."""
    s2_permanent_error: bool = False
    """S2 raised a permanent ``SourceError`` on the batch: no answer, so no stub is created
    from an unknown id either; the remaining edges stay raw and pending."""
    decided: set[UUID] = field(default_factory=set)
    """Ids of the edges this stage linked, merged or skipped (self-citation)."""
    self_skipped_ids: set[UUID] = field(default_factory=set)
    """Of the decided, the ids skipped as self-citations (the edge stays raw)."""
    linked_cited_ids: set[UUID] = field(default_factory=set)
    """The cited papers this stage linked to (for the caller's metadata fetch)."""


async def resolve_edges_by_identifiers(
    session: AsyncSession,
    *,
    citing: Paper,
    edges: list[Citation],
    clients: Mapping[SourceName, SourceClient],
    now: datetime | None = None,
    ids_by_edge: Mapping[UUID, ExternalIds] | None = None,
    source_by_edge: Mapping[UUID, str] | None = None,
) -> IdentifierStageStats:
    """The identifier stage: link raw ``edges`` whose link/text carries an identifier, without
    any title search.

    1. local lookup by id (:func:`~paperz.pipeline.dedup.find_existing` with each
       :class:`~paperz.contracts.sources.Identifier`), no network;
    2. otherwise **one** S2 ``get_papers`` call for all remaining identifiers of the paper. An S2
       record is accepted unless its title contradicts the written title
       (:func:`id_record_contradicts`); a record created from an S2 record has its metadata, so
       it gets ``metadata_fetched_at = now``;
    3. an id S2 does not know (a ``None`` slot) still links: to a reference created from the id
       plus the written fields, exactly like the GROBID ``idno`` path
       (:class:`~paperz.contracts.sources.SourceName.REGEX_EXTRACTED` stub, ``discovered_from``
       = the citing paper); its metadata is fetched later (the ``references`` step or the
       backfill).

    The link/merge rules are :func:`link_citation_edge`'s. S2 ``SourceUnavailable`` (or a
    permanent ``SourceError`` on the batch) stops the stage without raising: the remaining edges
    stay raw (``pending``) for the background job, which retries the identifier stage.

    ``ids_by_edge`` overrides the identifiers read from the edge's link/text (the citation-key
    match accepted an id the edge does not carry), and ``source_by_edge`` records that source
    (``pubmed`` / ``crossref``) on the linked edge.
    """
    pairs: list[tuple[Paper, Citation, ExternalIds, str | None]] = []
    for edge in edges:
        ids = ids_by_edge.get(edge.id) if ids_by_edge is not None else edge_identifiers(edge)
        if ids is None or ids.is_empty():
            continue
        pairs.append((citing, edge, ids, (source_by_edge or {}).get(edge.id)))
    return await resolve_pairs_by_ids(session, pairs=pairs, clients=clients, now=now)


async def resolve_pairs_by_ids(
    session: AsyncSession,
    *,
    pairs: Sequence[tuple[Paper, Citation, ExternalIds, str | None]],
    clients: Mapping[SourceName, SourceClient],
    now: datetime | None = None,
) -> IdentifierStageStats:
    """Link raw edges to explicitly given identifiers — **one S2 ``get_papers`` batch for all
    of them** (the citation-key match of a whole run hands its accepted ids over in one call).
    Local id lookup first (no network); an S2 record is accepted unless its title contradicts the
    written title; an id S2 does not know still links to a stub created from the id plus the
    written fields. ``source`` (the 4th tuple element, e.g. ``"pubmed"`` / ``"crossref"``) is
    recorded on the linked edge. The link/merge rules are :func:`link_citation_edge`'s;
    ``SourceUnavailable`` / permanent ``SourceError`` stop the stage without raising (the edges
    stay pending)."""
    stats = IdentifierStageStats()
    stamp = now or utcnow()
    s2 = clients.get(SourceName.S2)
    resolved_by_cited: dict[UUID, dict[UUID, Citation]] = {}

    async def link(citing: Paper, edge: Citation, cited: Paper, source_used: str | None) -> str:
        cache = resolved_by_cited.get(citing.id)
        if cache is None:
            cache = await _resolved_by_cited(session, citing.id)
            resolved_by_cited[citing.id] = cache
        outcome = await link_citation_edge(
            session,
            citing=citing,
            edge=edge,
            cited=cited,
            source_used=source_used,
            resolved_by_cited=cache,
        )
        if outcome == "linked":
            stats.linked += 1
        elif outcome == "merged":
            stats.merged_into_existing += 1
        else:
            stats.self_skipped += 1
            stats.self_skipped_ids.add(edge.id)
        if cited.id != citing.id:
            stats.linked_cited_ids.add(cited.id)
        return outcome

    remaining: list[tuple[Paper, Citation, ExternalIds, str | None]] = []
    for citing, edge, ids, source in pairs:
        found: Paper | None = None
        for identifier in ids.identifiers():
            found = await find_existing(session, identifier)
            if found is not None:
                break
        if found is not None and not id_record_contradicts(edge_title(edge), found.title):
            stats.decided.add(edge.id)
            await link(citing, edge, found, source)
            continue
        remaining.append((citing, edge, ids, source))
    if not remaining or s2 is None:
        return stats

    identifiers: list[Identifier] = []
    for _citing, _edge, ids, _source in remaining:
        identifiers.extend(ids.identifiers())
    try:
        batch = await s2.get_papers(identifiers)
    except SourceUnavailable:
        logger.info(
            "reference resolution: S2 batch unavailable; %d identifier edge(s) stay pending",
            len(remaining),
        )
        stats.s2_unavailable = True
        return stats
    except SourceError as exc:
        logger.warning(
            "reference resolution: S2 batch failed permanently (%s); "
            "%d identifier edge(s) stay pending",
            exc,
            len(remaining),
        )
        stats.s2_permanent_error = True
        return stats

    # ``batch`` holds one slot per identifier, in the order they were sent: each edge owns
    # exactly ``len(ids.identifiers())`` consecutive slots, consumed whole whatever they hold
    # (stopping at the first hit would shift every later edge onto another edge's record).
    index = 0
    for citing, edge, ids, source in remaining:
        slots = batch[index : index + len(ids.identifiers())]
        index += len(slots)
        record: SourcePaper | None = next((slot for slot in slots if slot is not None), None)
        if record is not None:
            if id_record_contradicts(edge_title(edge), record.title):
                # The id points at a different work than the written title says (S2 data
                # error): do not link by id; the title search decides.
                continue
            stats.decided.add(edge.id)
            cited = await find_existing(session, record)
            if cited is None:
                result = await upsert_paper(session, record, discovered_from=citing.id)
                cited = result.paper
                # A record created from an S2 record has its metadata.
                cited.metadata_fetched_at = stamp
            await link(citing, edge, cited, source or record.source.value)
            continue
        # An id S2 does not know: a reference created from the id plus the written fields, like
        # the GROBID idno path.
        fields = edge_fields(edge)
        source_paper = SourcePaper(
            source=SourceName.REGEX_EXTRACTED,
            ids=ids,
            title=fields.title,
            authors=[SourceAuthor(name=fields.first_author)] if fields.first_author else [],
            year=fields.year if fields.year is not None else edge.raw_year,
            venue=edge.raw_venue,
        )
        stats.decided.add(edge.id)
        cited = await find_existing(session, source_paper)
        if cited is None:
            result = await upsert_paper(session, source_paper, discovered_from=citing.id)
            cited = result.paper
            stats.stubs_from_unknown_ids += 1
        await link(citing, edge, cited, source)
    return stats


# --- parse-time staging -------------------------------------------------------------------


@dataclass
class ResolutionStats:
    """What :func:`stage_raw_references` did (logged by the parse step)."""

    raw: int = 0
    """Raw citations considered."""
    resolved: int = 0
    """Raw citations that got a ``cited_id`` (local dedup + identifier stage)."""
    merged_into_existing: int = 0
    """Raw citations folded into an already-resolved edge to the same paper (row deleted)."""
    local_matches: int = 0
    """Of the resolved, how many the local fuzzy dedup found without any network call."""
    linked_by_id: int = 0
    """Of the resolved, how many the identifier stage linked."""
    stubs_from_unknown_ids: int = 0
    """Identifier edges S2 does not know, linked to a reference created from the id."""
    skipped_self: int = 0
    """Matches pointing at the citing paper itself — left raw."""
    junk_removed: int = 0
    """S2-only raw citations whose title fails the junk filter, deleted (see
    :func:`_is_stored_s2_junk`)."""
    web: int = 0
    """Raw edges classified as web references (never searched)."""
    not_searchable: int = 0
    """Raw edges with no plausible title (never searched)."""
    pending: int = 0
    """Raw edges left ``pending`` for the background reference-search job."""
    sources_unavailable: list[str] = field(default_factory=list)
    """Sources that raised ``SourceUnavailable`` during the identifier stage."""


def _is_stored_s2_junk(edge: Citation) -> bool:
    """Whether a raw citation is an S2 id-less "reference" the resolve step's junk filter would
    now reject: S2 is its only source and its title (the raw text without the ``(YYYY)`` suffix
    the resolve step appends) fails :func:`is_plausible_reference_title`."""
    if edge.cited_id is not None or set(edge.sources or []) != {SourceName.S2.value}:
        return False
    title = _TRAILING_YEAR_RE.sub("", edge.raw_reference or "").strip()
    return bool(title) and not is_plausible_reference_title(title)


async def stage_raw_references(
    session: AsyncSession,
    *,
    citing: Paper,
    clients: Mapping[SourceName, SourceClient],
    doc: ParsedDocument | None = None,
    now: datetime | None = None,
) -> ResolutionStats:
    """Stage the citing paper's raw citations (``cited_id IS NULL``) at parse time — see the
    module docstring: junk filter, local dedup, identifier stage, classification. **No title
    search happens here** (that is the background ``reference-search`` job's work); source
    unavailability in the identifier stage never raises — the affected edges stay raw and
    ``pending``.

    ``doc`` is the parsed document of the current parse run (used to recover precise
    title/authors/year for GROBID-created raw edges in the local dedup). Idempotent.
    """
    stats = ResolutionStats()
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
    raw_edges: list[Citation] = []
    raw_ids: list[UUID] = []
    for e in edges:
        if e.cited_id is not None:
            continue
        if _is_stored_s2_junk(e):
            # Stored before the resolve step's junk filter existed: drop it the same way.
            await session.delete(e)
            stats.junk_removed += 1
            continue
        raw_edges.append(e)
        raw_ids.append(e.id)
    if stats.junk_removed:
        await session.flush()
    stats.raw = len(raw_edges)
    if not raw_edges:
        return stats
    resolved_by_cited = await _resolved_by_cited(session, citing.id)

    # 1. Local fuzzy dedup first — no network. find_existing's fuzzy rule needs title + first
    #    author + year; without all three only an id match is possible and we have no ids here
    #    (the identifier stage owns those).
    remaining: list[Citation] = []
    local_decided: set[UUID] = set()
    for edge in raw_edges:
        edge_id = edge.id
        fields = _fields_for_edge(edge, doc)
        if (
            fields.title
            and fields.surname
            and fields.year is not None
            and is_plausible_reference_title(fields.title)
        ):
            local = SourcePaper(
                source=SourceName.REGEX_EXTRACTED,
                ids=ExternalIds(),
                title=fields.title,
                authors=[SourceAuthor(name=fields.first_author)] if fields.first_author else [],
                year=fields.year,
            )
            cited = await find_existing(session, local)
            if cited is not None:
                outcome = await link_citation_edge(
                    session,
                    citing=citing,
                    edge=edge,
                    cited=cited,
                    source_used=None,
                    resolved_by_cited=resolved_by_cited,
                )
                local_decided.add(edge_id)
                if outcome == "linked":
                    stats.resolved += 1
                    stats.local_matches += 1
                elif outcome == "merged":
                    stats.merged_into_existing += 1
                else:
                    stats.skipped_self += 1
                continue
        remaining.append(edge)

    # 2. The identifier stage (local id lookup, then one S2 batch).
    id_stats = await resolve_edges_by_identifiers(
        session, citing=citing, edges=remaining, clients=clients, now=now
    )
    stats.linked_by_id = id_stats.linked
    stats.stubs_from_unknown_ids = id_stats.stubs_from_unknown_ids
    stats.resolved += id_stats.linked
    stats.merged_into_existing += id_stats.merged_into_existing
    stats.skipped_self += id_stats.self_skipped
    if id_stats.s2_unavailable or id_stats.s2_permanent_error:
        stats.sources_unavailable.append(SourceName.S2.value)
    # Edges decided by either stage (linked / merged / self-skipped) must not be touched again —
    # a merged edge's row is deleted, so decide by the ids captured while they were live.
    decided = local_decided | id_stats.decided
    still_raw = [
        edge for edge_id, edge in zip(raw_ids, raw_edges, strict=True) if edge_id not in decided
    ]

    # 3. Classification of the edges still raw (a re-parse resets their status here).
    for edge in still_raw:
        fields = _fields_for_edge(edge, doc)
        _keep_raw_fields(edge, fields)
        status = classify_raw_edge(edge)
        edge.search_status = status
        if status is ReferenceSearchStatus.WEB:
            stats.web += 1
        elif status is ReferenceSearchStatus.NOT_SEARCHABLE:
            stats.not_searchable += 1
        else:
            stats.pending += 1
    await session.flush()
    return stats


# --- the background job's title search --------------------------------------------------------


class BudgetExhausted(Exception):
    """The run's query/time budget is spent — raised by :meth:`SearchBudget.spend`; the job
    catches it, leaves the current edge pending and stops the run."""


@dataclass
class SearchBudget:
    """The background run's budget: at most ``max_queries`` **real** source queries (cache hits
    are free) and, when ``deadline`` is set, no work past that wall-clock time. ``now`` is
    injectable, so tests never sleep."""

    max_queries: int
    deadline: datetime | None = None
    now: Callable[[], datetime] = utcnow
    queries: int = 0

    def spend(self) -> None:
        """Account one real source query, or raise :class:`BudgetExhausted` when the budget is
        spent (checked before the query, so the edge stays pending)."""
        if self.queries >= self.max_queries:
            raise BudgetExhausted("query cap reached")
        if self.deadline is not None and self.now() >= self.deadline:
            raise BudgetExhausted("time budget reached")
        self.queries += 1


async def search_title(
    fields: RawReferenceFields,
    *,
    s2: Any,
    crossref: Any,
    cache: CacheRepo | None,
    budget: SearchBudget,
) -> tuple[SourcePaper | None, str | None, bool]:
    """Title-search one raw reference for the background job: S2 ``search/match`` first, then
    Crossref ``query.bibliographic`` — **only when S2 answered** (a live answer or a cache hit)
    with no confident match. Returns ``(candidate, source, answered)``: the first confident
    match with the source that found it, and whether any source gave a definite answer at all.

    ``SourceUnavailable`` propagates (the job stops the run: the edge stays pending and no
    Crossref call is made while S2 is down). A permanent ``SourceError`` counts as "no answer
    from that source": it is logged, contributes nothing, and does not stop the run — so
    ``answered`` stays False and the caller leaves the edge pending. Cache hits do not spend
    budget. Results (including negative ones) are cached under
    ``refsearch:<source>:<canonical title>``; an unavailable source is never cached.
    """
    assert fields.title is not None
    title = fields.title

    # --- S2 search/match -------------------------------------------------------------
    # TitleMatchSource is a method-only runtime-checkable protocol: check
    # isinstance, not hasattr — see paperz.contracts.sources.TitleMatchSource.
    if s2 is not None and not isinstance(s2, TitleMatchSource):
        s2 = None
    s2_answered = s2 is None  # no S2 client: nothing to wait for
    if s2 is not None:
        paper: SourcePaper | None = None
        payload, hit = await _peek_search_cache(cache, SourceName.S2, title)
        if hit:
            paper = _decode_paper(payload)
            s2_answered = True
        else:
            budget.spend()
            try:
                paper = await s2.search_match(title)
            except SourceUnavailable:
                raise
            except SourceError as exc:
                logger.warning("reference search: S2 title search failed permanently: %s", exc)
                paper = None
            else:
                s2_answered = True
                await _store_search_cache(cache, SourceName.S2, title, _encode_paper(paper))
        if paper is not None and is_confident_match(paper, fields):
            return paper, SourceName.S2.value, True

    # --- Crossref bibliographic search — only when S2 answered --------------------------
    if s2_answered and crossref is not None and hasattr(crossref, "search_bibliographic"):
        papers: list[SourcePaper] = []
        payload, hit = await _peek_search_cache(cache, SourceName.CROSSREF, title)
        if hit:
            papers = [SourcePaper.model_validate(item) for item in payload]
        else:
            budget.spend()
            try:
                papers = await crossref.search_bibliographic(title, rows=5)
            except SourceUnavailable:
                raise
            except SourceError as exc:
                logger.warning(
                    "reference search: Crossref title search failed permanently: %s", exc
                )
                papers = []
            else:
                await _store_search_cache(
                    cache,
                    SourceName.CROSSREF,
                    title,
                    json.dumps([p.model_dump(mode="json") for p in papers]),
                )
        for paper in papers:
            if is_confident_match(paper, fields):
                return paper, SourceName.CROSSREF.value, True
    return None, None, s2_answered


# --- the citation-key match (R3): title-less refs matched by author/year/venue/vol/page ---
#
# The background job collects its key-match edges and hands them to :func:`match_edges_by_key`:
# NCBI ECitMatch first (batched, one budgeted request per
# :data:`~paperz.sources.pubmed.ECITMATCH_BATCH` citations), the found PMIDs checked through one
# esummary batch per :data:`~paperz.sources.pubmed.ESUMMARY_BATCH`, then, for the misses,
# Crossref
# ``query.bibliographic`` with the reference as written, one by one, within the run's budget. The
# acceptance rule (:func:`paperz.references.citation_match.accept`) decides; a source's score is
# never enough. Every answer is cached under a readable ``refsearch:`` key, negatives included.


@dataclass(frozen=True)
class KeyMatch:
    """One raw edge's accepted citation-key match: the candidate work and the id to link with."""

    edge_id: UUID
    key: CitationKey
    candidate: CitationCandidate

    @property
    def source(self) -> str:
        """``"pubmed"`` / ``"crossref"`` — recorded on the linked edge."""
        return self.candidate.source

    @property
    def ids(self) -> ExternalIds:
        """The identifier of the accepted candidate (PMID or DOI)."""
        return ExternalIds(doi=self.candidate.doi, pmid=self.candidate.pmid)


def _ecitmatch_citation(edge: Citation, key: CitationKey) -> EcitMatchCitation:
    """The ECitMatch ``bdata`` citation of one key-match edge: the venue as journal, the year,
    the volume, the first page, the first-author surname, and a key that echoes back."""
    return EcitMatchCitation(
        journal=key.venue,
        year=str(key.year),
        volume=key.volume or "",
        first_page=key.first_page or "",
        author=key.first_surname,
        key=f"ref-{edge.id}",
    )


async def ecitmatch_keys(
    items: Sequence[tuple[Citation, CitationKey]],
    *,
    pubmed: Any,
    cache: CacheRepo | None,
    budget: SearchBudget,
) -> dict[UUID, str | None]:
    """Send the run's key-match citations to NCBI ECitMatch in batches of
    :data:`~paperz.sources.pubmed.ECITMATCH_BATCH` (one budgeted request per batch; cache hits
    are free). Returns ``{edge id: pmid | None}`` — ``None`` for every miss (``NOT_FOUND``,
    ``AMBIGUOUS``, ``INVALID_JOURNAL``). Each answer is cached under
    ``refsearch:pubmed:ecit:<the bdata line>``, negatives included."""
    out: dict[UUID, str | None] = {}
    pending: list[tuple[UUID, EcitMatchCitation]] = []
    for edge, key in items:
        citation = _ecitmatch_citation(edge, key)
        payload, hit = await _peek_search_cache(
            cache, SourceName.PUBMED, f"ecit:{citation.bdata_line()}"
        )
        if hit:
            out[edge.id] = None if payload is None else payload.get("pmid")
        else:
            pending.append((edge.id, citation))
    for start in range(0, len(pending), ECITMATCH_BATCH):
        batch = pending[start : start + ECITMATCH_BATCH]
        budget.spend()
        answers = await pubmed.ecitmatch([citation for _edge_id, citation in batch])
        for edge_id, citation in batch:
            pmid = answers.get(citation.key)
            out[edge_id] = pmid
            await _store_search_cache(
                cache,
                SourceName.PUBMED,
                f"ecit:{citation.bdata_line()}",
                json.dumps({"pmid": pmid}),
            )
    return out


async def pubmed_records(
    pmids: Sequence[str],
    *,
    pubmed: Any,
    cache: CacheRepo | None,
    budget: SearchBudget,
) -> dict[str, CitationCandidate | None]:
    """Check the found PMIDs through the existing esummary batch (one budgeted request per
    :data:`~paperz.sources.pubmed.ESUMMARY_BATCH` ids), so the acceptance rule runs on PubMed's
    own record. Returns ``{pmid: candidate | None}``; each record is cached under
    ``refsearch:pubmed:rec:<pmid>``, unknown PMIDs included."""
    from paperz.sources.pubmed import ESUMMARY_BATCH

    out: dict[str, CitationCandidate | None] = {}
    pending: list[str] = []
    for pmid in pmids:
        payload, hit = await _peek_search_cache(cache, SourceName.PUBMED, f"rec:{pmid}")
        if hit:
            out[pmid] = None if payload is None else CitationCandidate.model_validate(payload)
        else:
            pending.append(pmid)
    for start in range(0, len(pending), ESUMMARY_BATCH):
        batch = pending[start : start + ESUMMARY_BATCH]
        budget.spend()
        records = await pubmed.citation_records(batch)
        by_pmid = {record.pmid: record for record in records if record.pmid}
        for pmid in batch:
            record = by_pmid.get(pmid)
            out[pmid] = record
            await _store_search_cache(
                cache,
                SourceName.PUBMED,
                f"rec:{pmid}",
                "null" if record is None else json.dumps(record.model_dump(mode="json")),
            )
    return out


async def crossref_key_candidates(
    query: str,
    *,
    crossref: Any,
    cache: CacheRepo | None,
    budget: SearchBudget,
) -> list[CitationCandidate]:
    """Crossref ``query.bibliographic`` for one key-matched reference (rows 3, the reference as
    written with volume and pages), cached under ``refsearch:crossref:bib:<canonical query>``
    (negatives included). One budgeted request."""
    payload, hit = await _peek_search_cache(cache, SourceName.CROSSREF, f"bib:{query}")
    if hit:
        cached: list[CitationCandidate] = [
            CitationCandidate.model_validate(item) for item in payload
        ]
        return cached
    budget.spend()
    candidates: list[CitationCandidate] = await crossref.citation_candidates(query, rows=3)
    await _store_search_cache(
        cache,
        SourceName.CROSSREF,
        f"bib:{query}",
        json.dumps([c.model_dump(mode="json") for c in candidates]),
    )
    return candidates


async def match_edges_by_key(
    items: Sequence[tuple[Citation, CitationKey]],
    *,
    pubmed: Any,
    crossref: Any,
    cache: CacheRepo | None,
    budget: SearchBudget,
) -> tuple[dict[UUID, KeyMatch], bool]:
    """The citation-key match of a run's edges: ECitMatch (batched) + the esummary record check,
    then Crossref ``query.bibliographic`` one by one for the misses, all within ``budget``.

    Returns ``(matches, definite)``: ``matches`` maps edge id → accepted :class:`KeyMatch` (the
    first candidate in rank order that passes the acceptance rule — a score is never enough);
    ``definite`` says whether every called source gave a definite answer (a permanent
    ``SourceError`` counts as no answer). Raises :class:`SourceUnavailable` (the run stops, the
    edges stay pending) and :class:`BudgetExhausted`.
    """
    matches: dict[UUID, KeyMatch] = {}
    pmids = await ecitmatch_keys(items, pubmed=pubmed, cache=cache, budget=budget)
    records = await pubmed_records(
        [pmid for pmid in pmids.values() if pmid], pubmed=pubmed, cache=cache, budget=budget
    )
    misses: list[tuple[Citation, CitationKey]] = []
    for edge, key in items:
        pmid = pmids.get(edge.id)
        record = records.get(pmid) if pmid else None
        if record is not None:
            candidate = accept(key, [record])
            if candidate is not None:
                matches[edge.id] = KeyMatch(edge_id=edge.id, key=key, candidate=candidate)
                continue
        misses.append((edge, key))
    definite = True
    for edge, key in misses:
        fields = edge_fields(edge)
        query = build_bibliographic_query(
            authors=fields.authors or ([fields.first_author] if fields.first_author else []),
            year=fields.year,
            title=fields.title,
            venue=fields.venue,
            volume=fields.volume,
            first_page=fields.first_page,
            last_page=fields.last_page,
        )
        try:
            candidates = await crossref_key_candidates(
                query, crossref=crossref, cache=cache, budget=budget
            )
        except SourceUnavailable:
            raise
        except SourceError as exc:
            # A permanent Crossref error is no answer: the edge stays pending.
            logger.warning("reference search: Crossref key search failed permanently: %s", exc)
            definite = False
            continue
        candidate = accept(key, candidates)
        if candidate is not None:
            matches[edge.id] = KeyMatch(edge_id=edge.id, key=key, candidate=candidate)
    return matches, definite
