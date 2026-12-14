"""Matching of GROBID's parsed references to the paper's existing ``citations`` (design §4.3,
§6.4 step 3 — the core of the parse step).

For every :class:`~paperz.contracts.parsing.ParsedReference` of the parsed document, in GROBID's
bibliography order:

1. **match an existing citation edge of this paper** by DOI, then arXiv id, then PMID (of the
   edge's cited paper), then title against the cited papers of the existing edges — strict
   title equivalence (:func:`titles_equivalent`: canonical equality, subtitle truncation before
   a ``:``/`` - ``, or similarity >= :data:`TITLE_SIMILARITY_THRESHOLD`; a strict superset title
   with extra trailing words — "X in French", "X (v2)" — is a *different* work and never
   matches) with year ±1, and in that case only when the best candidate is **unique** (ties ->
   no match, never an arbitrary edge). Titles that are a strict superset in the *truncation*
   direction only — the reference's title is the shorter one contained in the stored title
   (GROBID truncates: "Distributed representations of words and phrases" vs the stored
   "... and their compositionality", "and" vs "&") — still match when the first-author surnames
   agree (both must be known) and the years are compatible. Finally, a match by title
   containment in an existing *unresolved* edge's ``raw_reference``. A match merges the
   reference's in-text mentions into ``citations.contexts`` (deduplicated by sentence, each
   element carrying ``{"sentence", "section_kind", "page", "source": "grobid"}``) and adds
   ``grobid`` to ``citations.sources``. Existing S2 contexts are kept (a legacy dict shape is
   converted to the list shape, preserving intents/is_influential).
2. **no matching edge**: resolve the reference to a paper with
   :func:`~paperz.pipeline.dedup.find_existing` (ID match, aliases, fuzzy title). If a paper is
   found (and is not the citing paper itself — self-citations are skipped), create the edge to
   it. Otherwise, when the reference carries a DOI/arXiv/PMID, create the cited paper as a **stub**
   through :func:`~paperz.pipeline.upsert.upsert_paper` (``discovered_from`` = the citing paper;
   a stub is a reference — ``in_library = false``, status ``unprocessed``, never enqueued) and add
   the citation edge. The parse step never enqueues.
3. **no ids and no paper**: a citation with ``cited_id = NULL`` and ``raw_reference`` (GROBID's
   raw string, or one synthesized from title/authors/year/venue when GROBID gave none),
   deduplicated against existing raw edges by the raw string (and by title containment). The raw
   citation also stores the reference's structured fields — ``raw_title`` / ``raw_year`` /
   ``raw_authors`` (a short display form, :func:`display_authors`) / ``raw_venue`` / ``raw_url``
   (migration 0014) and ``raw_volume`` / ``raw_first_page`` / ``raw_last_page`` (migration 0024,
   from the ``biblScope`` details) — filled on creation and on update, so the API can show a
   title and a link for an unresolved reference and the background job can match it by its
   citation key.

Re-running is idempotent: existing edges are matched (never duplicated — the unique index on
``(citing_id, cited_id)`` is respected by checking first), mentions are deduplicated by sentence,
and stubs are found again by :func:`find_existing`.

**``contexts`` shape.** The canonical shape (``paperz.models.papers.Citation``,
``paperz.admin.outputs``) is a JSONB **list** of elements
``{"sentence": str, "section_kind": SectionKind value | null, "page": int | null, "source": str}``.
An earlier resolve step wrote a legacy dict ``{source: {"contexts": [...], "intents": [...]}}``;
:func:`context_elements` normalizes that dict to the list shape (source-level extras such as
``intents``/``is_influential`` are carried on each converted element) so nothing is lost.

**``sources``.** ``grobid`` is a legal ``citations.sources`` value (design §4.3) but not a
:class:`~paperz.contracts.domain.SourceName` member (the enum is frozen), and ``sources`` is
``ARRAY(Text)``, so it is stored as the plain string. For the *stub paper's* ``field_sources``
(which must hold ``SourceName`` values) the closest member is ``REGEX_EXTRACTED`` — the stub's
metadata was machine-extracted from the PDF text.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference
from paperz.contracts.references import ReferenceCheckKind
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.pipeline.citation_keys import author_surname
from paperz.pipeline.dedup import find_existing, normalize_title
from paperz.pipeline.upsert import upsert_paper
from paperz.references.checks import (
    is_change,
    item_key_for_grobid,
    record_check,
    supersede_pending_checks,
)
from paperz.references.identifiers import sanitize_external_ids
from paperz.references.triage import Plan, plan_reconciliation
from paperz.references.written import grobid_check_payloads

__all__ = [
    "CONTAINMENT_MIN_WORDS",
    "GROBID_SOURCE",
    "REFERENCE_YEAR_TOLERANCE",
    "TITLE_SIMILARITY_THRESHOLD",
    "ReferenceMatchStats",
    "apply_grobid_references",
    "author_list_names",
    "canonical_title",
    "context_elements",
    "display_authors",
    "fill_raw_reference_fields",
    "looks_like_author_list",
    "normalize_parsed_reference",
    "synthesize_raw_reference",
    "title_similarity",
    "titles_equivalent",
]

#: ``citations.sources`` value written for GROBID-derived data (design §4.3). Not a SourceName
#: member (the enum is frozen); the column is text[].
GROBID_SOURCE = "grobid"

#: Fuzzy title match threshold for :func:`title_similarity` (order-aware sequence ratio over the
#: normalized title strings, in [0, 1]): 1.0 only for equal normalized titles, >= 0.9 accepts
#: trivial differences (extra subtitle word, casing, trailing punctuation) while rejecting
#: reordered-word titles ("Effects of A on B" vs "Effects of B on A" scores ~0.88) and different
#: papers.
TITLE_SIMILARITY_THRESHOLD = 0.9

#: A strict superset title (one canonical title followed by extra whole words) is a different
#: work, never a match; the truncation-style containment allowed for GROBID references requires
#: the shorter (contained) title to have at least this many words, so short generic fragments
#: cannot ride on it.
CONTAINMENT_MIN_WORDS = 5

#: A reference's year and the cited paper's year may differ by one (preprint vs published).
REFERENCE_YEAR_TOLERANCE = 1

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

#: Subtitle separators: the part after the first one is the subtitle.
_SUBTITLE_SEPARATORS = (":", " - ", " \u2014 ", " \u2013 ")

#: Subtitle content that marks a *different* work rather than a subtitle of the same one
#: ("X: a reply", "X - revisited", "X: v2").
_RESPONSE_SUBTITLE_RE = re.compile(
    r"(?i)\b(reply|replies|comment|comments|response|responses|note|addendum|"
    r"corrigendum|revisited|revision|version|v\d+(?:\.\d+)?)\b"
)


def canonical_title(title: str) -> str:
    """The canonical form used for title *matching* (distinct from
    :func:`~paperz.pipeline.dedup.normalize_title`, which only lowercases and collapses
    whitespace and is used for lock keys): lowercased, ``&`` expanded to ``and``, every other
    non-alphanumeric run collapsed to a single space. Punctuation, ``&`` vs ``and``, casing and
    trailing periods therefore cannot make two spellings of one title differ.
    """
    expanded = title.lower().replace("&", " and ")
    return _NON_ALNUM_RE.sub(" ", expanded).strip()


def title_similarity(a: str, b: str) -> float:
    """Order-aware similarity of two titles: the sequence ratio (``difflib.SequenceMatcher``)
    over the normalized title strings (lowercased, whitespace-collapsed), in [0, 1].

    Unlike a token-set Dice coefficient, word order matters: 1.0 only for equal normalized
    titles, and reordered titles ("Dog bites man" vs "Man bites dog" ~0.54) score far below
    :data:`TITLE_SIMILARITY_THRESHOLD`, so an anagram title cannot fuzzy-match. Pass
    :func:`canonical_title` forms for punctuation-insensitive comparison (see
    :func:`titles_equivalent`).
    """
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    return SequenceMatcher(None, na, nb).ratio()


def _main_part(title: str) -> tuple[str, str]:
    """``(main, subtitle)`` of a raw title: split at the first subtitle separator (``:``,
    `` - ``, em/en dash); the subtitle is empty when there is none."""
    for sep in _SUBTITLE_SEPARATORS:
        idx = title.find(sep)
        if idx > 0:
            return title[:idx], title[idx + len(sep) :]
    return title, ""


def titles_equivalent(a: str, b: str) -> bool:
    """Whether two titles are **essentially the same title** — the strict rule a reference may
    attach to / resolve to a paper under.

    Equivalent when:

    - the canonical titles are equal (punctuation/case/``&``/trailing periods normalized away);
    - one title is the other's *main part* (before a ``:``/`` - `` subtitle separator) —
      subtitle truncation ("Attention is all you need" vs "Attention is all you need: the
      transformer") — unless the subtitle is a response/version marker ("X: a reply",
      "X - revisited", "X: v2"), which denotes a different work;
    - otherwise, when the canonical similarity is >= :data:`TITLE_SIMILARITY_THRESHOLD` (small
      OCR/typo differences).

    **Not** equivalent: a strict superset — one canonical title followed by extra whole words
    ("X in French", "X (v2)", "X revisited") — those denote a different work, at any
    similarity. (Truncation-style containment in the other direction — a stored title longer
    than the reference's — is handled separately, with author corroboration, in
    :func:`_match_edge_by_title`.)
    """
    ca, cb = canonical_title(a), canonical_title(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    # Subtitle truncation: one side is the other's main part.
    main_a, sub_a = _main_part(a)
    main_b, sub_b = _main_part(b)
    ca_main, cb_main = canonical_title(main_a), canonical_title(main_b)
    if ca_main and cb_main and ca_main == cb_main and (ca == ca_main or cb == cb_main):
        subtitle = sub_a if ca != ca_main else sub_b
        if not _RESPONSE_SUBTITLE_RE.search(subtitle):
            return True
    # Strict superset (extra whole trailing words): a different work.
    if cb.startswith(ca + " ") or ca.startswith(cb + " "):
        return False
    # Small OCR/typo differences.
    return title_similarity(ca, cb) >= TITLE_SIMILARITY_THRESHOLD


def _year_compatible(ref_year: int | None, paper_year: int | None) -> bool:
    """±1 tolerance; an unknown year on either side cannot contradict the other."""
    if ref_year is None or paper_year is None:
        return True
    return abs(ref_year - paper_year) <= REFERENCE_YEAR_TOLERANCE


def _volume_pages_tail(ref: ParsedReference) -> str:
    """``"<volume>, <first>-<last>"`` of a reference's ``biblScope`` details (en dash built with
    chr() so the source stays ASCII), or just the volume / the pages when only one is known."""
    volume = (ref.volume or "").strip()
    first = (ref.first_page or "").strip()
    last = (ref.last_page or "").strip()
    pages = first
    if first and last and last != first:
        pages = f"{first}{chr(0x2013)}{last}"
    elif last and not first:
        pages = last
    if volume and pages:
        return f"{volume}, {pages}"
    return volume or pages


def synthesize_raw_reference(ref: ParsedReference) -> str | None:
    """A deterministic raw reference string for an unresolved reference when GROBID gave none:
    ``Authors (Year). Title. Venue.`` — stable across re-parses, so dedup by raw string works.
    When the reference carries volume/pages (``biblScope``), they follow the venue as printed
    (``Venue 160, 106-154``), so the string reads like the printed reference. An author list in the
    title field is normalized away first (:func:`normalize_parsed_reference`): it stays in the
    authors part, never the title."""
    ref = normalize_parsed_reference(ref)
    parts: list[str] = []
    if ref.authors:
        parts.append(", ".join(ref.authors))
    if ref.title:
        parts.append(ref.title)
    if ref.year is not None:
        parts.append(f"({ref.year})")
    if ref.venue:
        parts.append(ref.venue)
    tail = _volume_pages_tail(ref)
    if tail:
        if ref.venue and parts and parts[-1] == ref.venue:
            parts[-1] = f"{ref.venue} {tail}"
        else:
            parts.append(tail)
    return ". ".join(parts) or None


def _initials_form(name: str) -> str:
    """``"Jong Wook Kim"`` -> ``"J. W. Kim"``; a single-token name (a bare surname such as
    ``"Le"``) is kept as-is."""
    parts = name.split()
    if len(parts) <= 1:
        return name
    *forenames, surname = parts
    initials = " ".join(f"{part[0].upper()}." for part in forenames if part)
    return f"{initials} {surname}"


# --- author lists mistaken for titles --------------------------------------------------

#: A capitalized name word: "Efron", "O'Brien", "Smith-Jones", "McDonald", all-caps "LI",
#: with an optional trailing period. The right single quotation mark is written as chr() so the
#: source stays ASCII (ruff's ambiguous-unicode check).
_NAME_WORD_RE = re.compile(r"^[A-Z][A-Za-z'" + chr(0x2019) + r"\-]*\.?$")
#: One or more initials: a single letter ("J", "J.") or letters each followed by a period
#: ("R.J.", "R.J"). Multi-letter all-caps words ("NASA") are NOT initials.
_INITIALS_RE = re.compile(r"^[A-Z]\.?$|^(?:[A-Z]\.)+[A-Z]?$")
#: Lowercase name particles that are part of a surname, not function words ("Ludwig van
#: Beethoven", "Werner von Siemens").
_NAME_PARTICLES = frozenset(
    {
        "van",
        "von",
        "de",
        "der",
        "den",
        "del",
        "della",
        "di",
        "da",
        "du",
        "le",
        "la",
        "ten",
        "ter",
        "bin",
        "ibn",
        "al",
        "el",
        "st",
        "op",
        "'t",
    }
)
#: Separators between the names of an author list: commas, "and" (any case), "&".
_NAME_SPLIT_RE = re.compile(r",|\s*&\s*|\s+and\s+", re.IGNORECASE)
#: A trailing "et al." is part of an author list, not of a title.
_ET_AL_RE = re.compile(r"\s+et\s+al\.?\s*$", re.IGNORECASE)

#: Backstop limits: a real author list is short.
_MAX_AUTHOR_LIST_CHARS = 120
_MAX_AUTHOR_LIST_NAMES = 12
_MAX_NAME_TOKENS = 4


def _name_chunks(text: str) -> list[str] | None:
    """The individual names of a candidate author list, or ``None`` when any chunk is not a
    person name (a lowercase function word, a digit, sentence punctuation, ...)."""
    cleaned = _ET_AL_RE.sub("", text.strip()).strip(" ,")
    if not cleaned or len(cleaned) > _MAX_AUTHOR_LIST_CHARS:
        return None
    if not re.search(r",|\s*&\s*|\s+and\s+", cleaned, re.IGNORECASE):
        return None  # an author list needs a separator between its names
    chunks = [chunk.strip(" ,") for chunk in _NAME_SPLIT_RE.split(cleaned)]
    chunks = [chunk for chunk in chunks if chunk]
    if not 2 <= len(chunks) <= _MAX_AUTHOR_LIST_NAMES:
        return None
    for chunk in chunks:
        tokens = chunk.split()
        if not tokens or len(tokens) > _MAX_NAME_TOKENS:
            return None
        for token in tokens:
            if _INITIALS_RE.match(token) or _NAME_WORD_RE.match(token):
                continue
            if token.lower() in _NAME_PARTICLES:
                continue
            return None  # a lowercase word, digit or punctuation: not a name token
    if "," not in cleaned and not any(
        _INITIALS_RE.match(token) for chunk in chunks for token in chunk.split()
    ):
        # Names joined only by "and"/"&", none with an initial, read exactly like a Title Case
        # title ("Prefix Sums and Their Applications", "Discrete Mathematics and Its
        # Applications"): not an author list.
        return None
    return chunks


def looks_like_author_list(text: str) -> bool:
    """Whether ``text`` is an **author list** rather than a title: S2
    reference entries (and GROBID monograph titles) sometimes carry the author names where the
    title should be ("Bradley Efron, Robert J Tibshirani" for the book *An Introduction to the
    Bootstrap*), and such a string must never become a reference's title or the title-search
    query.

    A string is an author list when it is short, its names are separated by commas / "and" /
    "&" (at least two names), and **every** token of every name is a person-name token — a
    capitalized word ("Bradley", "Efron", "O'Brien"), an initial ("J", "R.J."), or a lowercase
    name particle ("van", "de") — with no lowercase function words, digits or punctuation, and
    at least one name of two or more tokens ("Given Family") or at least one initial, so that
    comma-separated single words that are really a title ("Deep, Wide and Sparse", "War and
    Peace", "NASA, ESA, JAXA") still pass as titles. Names of at most four tokens; a list joined
    only by "and"/"&" needs an initial somewhere, because "Prefix Sums and Their Applications"
    has exactly the shape of "Bradley Efron and Robert Tibshirani" (the latter is then treated
    as a title, the safe side). A trailing "et al." is allowed.

    Conservative by design: anything that does not clearly look like a list of person names is
    **not** an author list (it may well be a real title with a comma, e.g. "Deep, Wide and
    Sparse: ..." or "Mastering the game of Go ...").
    """
    chunks = _name_chunks(text)
    if chunks is None:
        return False
    has_multi_token_name = any(len(chunk.split()) >= 2 for chunk in chunks)
    has_initial = any(_INITIALS_RE.match(token) for chunk in chunks for token in chunk.split())
    return has_multi_token_name or has_initial


def author_list_names(text: str) -> list[str]:
    """The individual person names of an author-list string (see :func:`looks_like_author_list`):
    comma / "and" / "&"-separated chunks, whitespace-normalized — e.g. ``"Bradley Efron, Robert J
    Tibshirani"`` -> ``["Bradley Efron", "Robert J Tibshirani"]``. Returns ``[]`` when ``text``
    is not an author list."""
    chunks = _name_chunks(text)
    if chunks is None:
        return []
    return [" ".join(chunk.split()) for chunk in chunks]


def normalize_parsed_reference(ref: ParsedReference) -> ParsedReference:
    """If the reference's ``title`` is actually an author list (GROBID sometimes puts the names
    in the title field of a monograph), move the names to ``authors`` and clear the title — the
    author list must not become the reference's title, the synthesized raw string's title, or a
    raw citation's ``raw_title``. References whose title is a real title are returned unchanged."""
    if not ref.title or not looks_like_author_list(ref.title):
        # an empty title string is no title: keep the column NULL instead of ''
        if ref.title == "":
            return ref.model_copy(update={"title": None})
        return ref
    names = author_list_names(ref.title)
    authors = ref.authors if ref.authors else names
    return ref.model_copy(update={"title": None, "authors": authors})


def display_authors(authors: Sequence[str], max_names: int = 2) -> str | None:
    """A short display form of an author list for a raw citation's ``raw_authors`` column:
    up to ``max_names`` names as initials + surname (``"A. Radford, J. W. Kim"``), then
    ``" et al."`` when more authors are known — e.g. ``"A. Radford, J. W. Kim et al."``.
    ``None`` for an empty list."""
    names = [name.strip() for name in authors if name and name.strip()]
    if not names:
        return None
    shown = ", ".join(_initials_form(name) for name in names[:max_names])
    if len(names) > max_names:
        shown += " et al."
    return shown


def created_edge_ids(session: AsyncSession) -> set[UUID]:
    """The ids of the citation edges created in the current transaction (a transient registry
    on :attr:`AsyncSession.info`). The reconciliation counts only NET changes: an edge created
    and merged away again in the same run is not a change of the stored state."""
    registry: set[UUID] = session.info.setdefault("created_edge_ids", set())
    return registry


def fill_raw_reference_fields(edge: Citation, ref: ParsedReference) -> None:
    """Store the parsed reference's structured fields on a raw (unresolved) citation
    (``citations.raw_*``), filling only the columns still NULL — an earlier source row (e.g. an
    id-less S2 reference) may already carry some of them. Called when a raw citation is created or
    updated by a GROBID parse; ignored for resolved rows (``cited_id`` set). An author list in
    the reference's title field is normalized to authors first
    (:func:`normalize_parsed_reference`), so it never lands in ``raw_title``. The volume and page
    range (migration 0024) are filled the same way, so a title-less reference keeps its citation
    details."""
    ref = normalize_parsed_reference(ref)
    if edge.raw_title is None and ref.title:
        edge.raw_title = ref.title  # an empty title string stays NULL, not ''
    if edge.raw_year is None:
        edge.raw_year = ref.year
    if edge.raw_authors is None:
        edge.raw_authors = display_authors(ref.authors)
    if edge.raw_venue is None:
        edge.raw_venue = ref.venue
    if edge.raw_url is None:
        edge.raw_url = ref.url
    if edge.raw_volume is None:
        edge.raw_volume = ref.volume
    if edge.raw_first_page is None:
        edge.raw_first_page = ref.first_page
    if edge.raw_last_page is None:
        edge.raw_last_page = ref.last_page


def context_elements(raw: Any) -> list[dict[str, Any]]:
    """Normalize ``citations.contexts`` to the canonical list of elements
    ``{"sentence", "section_kind", "page", "source"}``.

    Accepts the canonical list (dict elements kept as-is, plain strings wrapped), the legacy
    dict ``{source: {"contexts": [...], ...}}`` (each context sentence becomes an
    element with that ``source``; source-level extras like ``intents``/``is_influential`` are
    carried on the converted elements), and the empty-object default. Anything else yields [].
    """
    if isinstance(raw, list):
        elements: list[dict[str, Any]] = []
        for item in raw:
            if isinstance(item, dict) and isinstance(item.get("sentence"), str):
                elements.append(dict(item))
            elif isinstance(item, str) and item:
                elements.append(
                    {"sentence": item, "section_kind": None, "page": None, "source": None}
                )
        return elements
    if isinstance(raw, dict):
        elements = []
        for source, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            extra = {
                key: value
                for key, value in entry.items()
                if key != "contexts" and value not in (None, [], {})
            }
            contexts = entry.get("contexts") or []
            for sentence in contexts:
                if isinstance(sentence, str) and sentence:
                    elements.append(
                        {
                            "sentence": sentence,
                            "section_kind": None,
                            "page": None,
                            "source": source,
                            **extra,
                        }
                    )
        return elements
    return []


def merge_mentions(elements: list[dict[str, Any]], mentions: Sequence[CitationMention]) -> int:
    """Append one element per mention (``source: "grobid"``), deduplicated by sentence against
    ``elements`` and within ``mentions``. Returns how many elements were added."""
    seen = {e["sentence"] for e in elements if isinstance(e.get("sentence"), str)}
    added = 0
    for mention in mentions:
        sentence = mention.sentence.strip()
        if not sentence or sentence in seen:
            continue
        seen.add(sentence)
        elements.append(
            {
                "sentence": sentence,
                "section_kind": mention.section_kind.value if mention.section_kind else None,
                "page": mention.page,
                "source": GROBID_SOURCE,
            }
        )
        added += 1
    return added


@dataclass
class ReferenceMatchStats:
    """What :func:`apply_grobid_references` did (logged by the parse step)."""

    references: int = 0
    matched_edges: int = 0
    edges_created: int = 0
    stubs_created: int = 0
    raw_edges_created: int = 0
    mentions_merged: int = 0
    self_citations_skipped: int = 0
    unmatched: list[str] = field(default_factory=list)
    # Counts from the reconciliation plan: artifacts dropped, checks recorded, pending checks
    # superseded.
    artifacts_dropped: int = 0
    """Clear parsing artifacts (table rows, appendix text, contribution lists): no edge, and
    an existing artifact edge of a previous parse is deleted."""
    checks_recorded: int = 0
    """Ambiguous items recorded as pending ``reference_checks`` (gray artifacts, mismatch
    pairs) for the ``check_references`` sub-step."""
    pending_superseded: int = 0
    """Pending checks of the paper deleted at the start (a re-parse supersedes them)."""


def _ref_ids(ref: ParsedReference) -> ExternalIds:
    return ExternalIds(doi=ref.doi, arxiv_id=ref.arxiv_id, pmid=ref.pmid)


def _ref_source_paper(ref: ParsedReference) -> SourcePaper:
    """The reference as a ``SourcePaper`` for dedup/upsert. ``source`` must be a ``SourceName``
    (frozen enum, no ``grobid`` member): ``REGEX_EXTRACTED`` is the closest — the stub's metadata
    was machine-extracted from the PDF text. The citation *edge* carries the literal ``grobid``.

    Backstop: the identifiers are sanitized first (:func:`paperz.references.identifiers.
    sanitize_external_ids`) — a stub paper is never created from an invalid identifier (e.g. a
    table number GROBID read as a DOI); with no valid id left the reference takes the raw path.
    """
    return SourcePaper(
        source=SourceName.REGEX_EXTRACTED,
        ids=sanitize_external_ids(_ref_ids(ref)),
        title=ref.title,
        authors=[SourceAuthor(name=name) for name in ref.authors],
        year=ref.year,
        venue=ref.venue,
    )


def _merge_into_edge(edge: Citation, mentions: Sequence[CitationMention]) -> int:
    """Merge GROBID mentions into the edge's ``contexts`` (dedupe by sentence, keep existing
    contexts) and add ``grobid`` to ``sources``. Returns the number of mentions added."""
    elements = context_elements(edge.contexts)
    added = merge_mentions(elements, mentions)
    if added or not isinstance(edge.contexts, list):
        edge.contexts = elements
    edge.sources = sorted(set(edge.sources or []) | {GROBID_SOURCE})
    return added


def _match_edge_by_title(
    ref: ParsedReference,
    candidates: Sequence[tuple[Paper, Citation]],
    first_authors: Mapping[UUID, str | None] | None = None,
) -> Citation | None:
    """Match an existing edge by title among the edges' cited papers.

    Comparison runs on :func:`canonical_title` forms, so punctuation, ``&`` vs ``and``, casing
    and trailing periods cannot hide a match. A reference may only attach to an edge whose
    cited paper carries **essentially the same title** (:func:`titles_equivalent`); a strict
    superset title ("X in French", "X (v2)") is a different work and never matches. Every tier
    requires the winner to be **unique** — ties mean the reference cannot be attributed
    confidently, so no edge is matched rather than an arbitrary one.

    Years are **weak evidence**: GROBID often reads an arXiv id as the year (1909 for
    ALBERT, 2006 for CLIP) and published versions differ from preprints (RoFormer 2021/2024),
    so a year mismatch no longer blocks a title match — a year-compatible candidate only wins
    a tie.

    Tiers, in order:

    1. exact canonical-title equality;
    2. :func:`titles_equivalent` (subtitle truncation before ``:``/`` - ``, or canonical
       similarity >= :data:`TITLE_SIMILARITY_THRESHOLD` for OCR/typo slack);
    3. truncation-style containment: the *reference's* title is the shorter one, a strict prefix
       of the stored title with >= :data:`CONTAINMENT_MIN_WORDS` words (GROBID truncates:
       "Distributed representations of words and phrases" vs the stored "... and their
       compositionality") — and then only when **both** first-author surnames are known and
       equal (when either is unknown, the strict tiers above are required; there is no
       year-only fallback on loose titles).
    """
    if not ref.title:
        return None
    wanted = canonical_title(ref.title)
    if not wanted:
        return None
    ref_surname = author_surname(ref.authors[0]) if ref.authors else None
    compatible: list[tuple[str, Citation, Paper]] = []
    for paper, edge in candidates:
        if not paper.title:
            continue
        compatible.append((canonical_title(paper.title), edge, paper))
    exact = [edge for title, edge, _ in compatible if title == wanted]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None  # ambiguous: several cited papers carry the exact same title
    equivalent = [edge for title, edge, _ in compatible if titles_equivalent(ref.title, title)]
    if len(equivalent) == 1:
        return equivalent[0]
    if len(equivalent) > 1:
        return None
    # Truncation containment (ref shorter, stored title longer) with surname corroboration.
    if ref_surname is not None and len(wanted.split()) >= CONTAINMENT_MIN_WORDS:
        truncated: list[tuple[float, Citation]] = []
        for title, edge, paper in compatible:
            if not title.startswith(wanted + " "):
                continue
            name = first_authors.get(paper.id) if first_authors is not None else None
            paper_surname = author_surname(name) if name else None
            if paper_surname is None or paper_surname != ref_surname:
                continue
            truncated.append((title_similarity(wanted, title), edge))
        if truncated:
            best_sim = max(sim for sim, _ in truncated)
            winners = [edge for sim, edge in truncated if sim == best_sim]
            return winners[0] if len(winners) == 1 else None
    return None


def _match_raw_edge(ref: ParsedReference, raw_edges: Sequence[Citation]) -> Citation | None:
    """An existing unresolved edge (``cited_id IS NULL``) for the same reference — S2/Crossref
    already stored it without ids. Matched by an essentially equal ``raw_title`` first, then by
    the reference's title contained in the edge's ``raw_reference`` (canonical, either
    direction)."""
    if not ref.title:
        return None
    wanted = canonical_title(ref.title)
    if len(wanted) < 8:
        return None  # too short to be a reliable containment test
    ordered = sorted(raw_edges, key=lambda e: e.id)  # deterministic when several edges match
    for edge in ordered:
        hay_title = edge.raw_title or ""
        if len(canonical_title(hay_title)) >= 8 and titles_equivalent(ref.title, hay_title):
            return edge
    for edge in ordered:
        hay = canonical_title(edge.raw_reference or "")
        # An empty raw_reference ("" in wanted is always True) must not swallow the reference.
        if len(hay) < 8:
            continue
        if wanted in hay or hay in wanted:
            return edge
    return None


def _match_raw_edge_by_key(ref: ParsedReference, raw_edges: Sequence[Citation]) -> Citation | None:
    """An existing unresolved edge for the same **title-less** reference, matched by its citation
    details: equal year, venue (canonical) and first-author surname, and — when both sides
    carry them — equal volume and first page (numeric part). A re-parse whose synthesized raw
    string gained the ``volume, pages`` tail (R3) must find the edge the previous parse stored
    under the shorter string, never duplicate it."""
    from paperz.references.citation_match import first_page_of, normalize_number

    if ref.title or not ref.authors or ref.year is None:
        return None  # titled references match by title (see _match_raw_edge)
    venue = canonical_title(ref.venue or "")
    if not venue:
        return None
    surname = author_surname(ref.authors[0])
    ordered = sorted(raw_edges, key=lambda e: e.id)  # deterministic when several edges match
    for edge in ordered:
        if edge.raw_year is not None and edge.raw_year != ref.year:
            continue
        edge_venue = canonical_title(edge.raw_venue or "")
        if not edge_venue or edge_venue != venue:
            continue
        edge_surname = author_surname(edge.raw_authors or "")
        if edge_surname in ("", "anon") or edge_surname != surname:
            continue
        if (
            ref.volume
            and edge.raw_volume
            and normalize_number(ref.volume) != normalize_number(edge.raw_volume)
        ):
            continue
        if (
            ref.first_page
            and edge.raw_first_page
            and first_page_of(ref.first_page) != first_page_of(edge.raw_first_page)
        ):
            continue
        return edge
    return None


def _shares_identifier(ids: ExternalIds, paper: Paper) -> bool:
    """Whether the paper carries one of the source's identifiers (the match was by id, not by
    fuzzy title)."""
    return bool(
        (ids.doi and paper.doi and paper.doi.lower() == ids.doi.lower())
        or (ids.arxiv_id and paper.arxiv_id == ids.arxiv_id)
        or (ids.s2_id and paper.s2_id == ids.s2_id)
        or (ids.pmid and paper.pmid == ids.pmid)
        or (ids.pmcid and paper.pmcid == ids.pmcid)
    )


def _titles_contradict(ref: ParsedReference, paper: Paper) -> bool:
    """Whether the reference's title and the paper's title are both usable but name different
    works (not essentially equal) - the identifier that matched the paper belongs to another
    work (S2/library data error)."""
    from paperz.references.pairing import titles_contradict

    if not ref.title or not paper.title:
        return False
    return titles_contradict(ref.title, paper.title)


def _pick_edge_by_id(
    candidates: Sequence[Citation], ref: ParsedReference, cited_papers: Mapping[UUID, Paper]
) -> Citation | None:
    """The edge to attach to by identifier. When several cited papers share the id (S2 data
    errors put two works under one DOI), prefer the one whose cited paper's title is essentially
    the reference's own title. When NO candidate's title matches and every candidate's title
    contradicts a usable reference title, return None: the identifier is ambiguous and the
    reference must not be attached to a different work's edge (fall through to the title /
    raw-edge / resolve paths, which pick the right work)."""
    from paperz.references.pairing import _title_is_damaged

    if not candidates:
        return None
    if not ref.title or _title_is_damaged(ref.title):
        return candidates[0]
    matching = [
        row
        for row in candidates
        if (paper := cited_papers.get(row.cited_id) if row.cited_id else None) is not None
        and paper.title
        and titles_equivalent(ref.title, paper.title)
    ]
    if matching:
        return matching[0]
    contradicting = [
        row
        for row in candidates
        if (paper := cited_papers.get(row.cited_id) if row.cited_id else None) is not None
        and paper.title
        and not _title_is_damaged(paper.title)
    ]
    if contradicting and len(contradicting) == len(candidates):
        return None  # every candidate is a different work: do not attach by bare id
    return candidates[0]


async def apply_grobid_references(
    session: AsyncSession,
    *,
    citing: Paper,
    doc: ParsedDocument,
    plan: Plan | None = None,
    supersede_pending: bool = True,
) -> ReferenceMatchStats:
    """Match the parsed document's references to the citing paper's citations and store the
    result (see the module docstring for the matching order). Never enqueues anything.

    ``plan`` is the reconciliation plan of the document's references against S2's list
    (:func:`paperz.references.triage.plan_reconciliation`; computed from the document alone
    when not given). The plan drives three deviations from the plain matching: clear parsing
    artifacts are dropped (and an artifact edge of a previous parse is deleted), gray artifacts
    and mismatch pairs become a raw edge **as written** plus a pending ``reference_checks`` row
    for the ``check_references`` sub-step (the candidate link is not attached), and every other
    reference takes the normal path — now with years as weak evidence in the title match. A
    re-parse supersedes the paper's pending checks first (``supersede_pending=False`` keeps
    them, for re-runs of the reconciliation devtool, which supersede only the stale ones).
    """
    stats = ReferenceMatchStats(references=len(doc.references))
    if plan is None:
        plan = plan_reconciliation(doc.references, [])
    plan_by_key = {item.key: item for item in plan.grobid}
    stats.pending_superseded = (
        await supersede_pending_checks(session, citing.id) if supersede_pending else 0
    )
    mentions_by_key: dict[str, list[CitationMention]] = {}
    for mention in doc.mentions:
        mentions_by_key.setdefault(mention.reference_key, []).append(mention)

    edges = (
        (await session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )
    cited_ids = [e.cited_id for e in edges if e.cited_id is not None]
    cited_papers: dict[UUID, Paper] = {}
    first_authors: dict[UUID, str | None] = {}
    if cited_ids:
        cited_papers = {
            p.id: p
            for p in (await session.execute(select(Paper).where(Paper.id.in_(cited_ids))))
            .scalars()
            .all()
        }
        # First-author names of the cited papers, for the surname-corroborated secondary title
        # match (position 0 is the first author; legacy rows may disagree, hence limit(1)).
        author_rows = (
            await session.execute(
                select(PaperAuthor.paper_id, Author.name)
                .join(Author, Author.id == PaperAuthor.author_id)
                .where(PaperAuthor.paper_id.in_(cited_ids), PaperAuthor.position == 0)
                .order_by(PaperAuthor.paper_id)
            )
        ).all()
        first_authors = {paper_id: name for paper_id, name in author_rows}
    by_doi: dict[str, list[Citation]] = {}
    by_arxiv: dict[str, list[Citation]] = {}
    by_pmid: dict[str, list[Citation]] = {}
    titled: list[tuple[Paper, Citation]] = []
    for row in edges:
        if row.cited_id is None or row.cited_id not in cited_papers:
            continue
        paper = cited_papers[row.cited_id]
        if paper.doi:
            by_doi.setdefault(paper.doi.lower(), []).append(row)
        if paper.arxiv_id:
            by_arxiv.setdefault(paper.arxiv_id, []).append(row)
        if paper.pmid:
            by_pmid.setdefault(paper.pmid, []).append(row)
        titled.append((paper, row))
    edge_by_cited_id = {e.cited_id: e for e in edges if e.cited_id is not None}
    raw_edges = [e for e in edges if e.cited_id is None]

    for raw_ref in doc.references:
        # An author list in the title field (GROBID monograph) stays authors, never a title.
        ref = normalize_parsed_reference(raw_ref)
        mentions = mentions_by_key.get(ref.key, [])
        item = plan_by_key.get(ref.key)
        # A clear parsing artifact produces no edge; an artifact edge of a previous parse
        # (same raw text) is deleted so a re-parse cleans up.
        if item is not None and item.drop:
            artifact_text = ref.raw or synthesize_raw_reference(ref) or ref.title or ""
            artifact_canon = canonical_title(artifact_text)
            artifact_title_canon = canonical_title(ref.title or "")
            for existing in list(raw_edges):
                hay = canonical_title(existing.raw_reference or "")
                hay_title = canonical_title(existing.raw_title or "")
                # delete only the artifact's OWN edge: exact raw or title equality, or a
                # one-directional containment of a LONG artifact text inside the edge's raw
                # text (never the reverse - a genuine reference that merely mentions the
                # artifact's fragment must survive)
                own = (
                    (artifact_canon and hay and artifact_canon == hay)
                    or (artifact_title_canon and hay_title and artifact_title_canon == hay_title)
                    or (len(artifact_canon) >= 24 and hay and artifact_canon in hay)
                )
                if own:
                    await session.delete(existing)
                    raw_edges.remove(existing)
                    stats.artifacts_dropped += 1  # count only actual deletions
            continue
        # A gray artifact becomes a raw edge as written plus a pending check; a mismatch
        # pair also becomes a raw edge as written (the check is recorded by the S2 side, which
        # points at the linked edge); the candidate link is NOT attached until the LLM decides.
        if item is not None and item.check is not None:
            raw_text = ref.raw or synthesize_raw_reference(ref)
            if raw_text:
                existing_raw = next((e for e in raw_edges if e.raw_reference == raw_text), None)
                if existing_raw is None:
                    existing_raw = _match_raw_edge(ref, raw_edges)
                if existing_raw is None:
                    existing_raw = _match_raw_edge_by_key(ref, raw_edges)
                if existing_raw is None:
                    existing_raw = Citation(
                        citing_id=citing.id,
                        cited_id=None,
                        raw_reference=raw_text,
                        sources=[GROBID_SOURCE],
                        contexts=[],
                        raw_title=ref.title,
                        raw_year=ref.year,
                        raw_authors=display_authors(ref.authors),
                        raw_venue=ref.venue,
                        raw_url=ref.url,
                        raw_volume=ref.volume,
                        raw_first_page=ref.first_page,
                        raw_last_page=ref.last_page,
                    )
                    session.add(existing_raw)
                    await session.flush()
                    created_edge_ids(session).add(existing_raw.id)
                    raw_edges.append(existing_raw)
                else:
                    fill_raw_reference_fields(existing_raw, ref)
                stats.mentions_merged += _merge_into_edge(existing_raw, mentions)
                stats.matched_edges += 1
                if item.check is ReferenceCheckKind.ARTIFACT_CHECK:
                    # the production payload builder (shared with the eval devtool)
                    payloads = grobid_check_payloads(plan, item)
                    check_row = await record_check(
                        session,
                        citing_id=citing.id,
                        item_key=item_key_for_grobid(ref),
                        kind=item.check,
                        reference_json=payloads.reference_json,
                        candidate_json=payloads.candidate_json,
                        citation_id=existing_raw.id,
                    )
                    if is_change(check_row):
                        stats.checks_recorded += 1  # count inserted or payload-changed rows
            continue
        edge: Citation | None = None
        # 1a. match an existing edge by the cited paper's external id (DOI, arXiv, PMID). When
        # several cited papers share the id (S2 data errors: two works under one DOI), prefer
        # the edge whose cited paper's title is essentially the reference's own title - never
        # attach the reference to a different work's edge just because the id collides.
        if ref.doi and ref.doi.lower() in by_doi:
            edge = _pick_edge_by_id(by_doi[ref.doi.lower()], ref, cited_papers)
        elif ref.arxiv_id and ref.arxiv_id in by_arxiv:
            edge = _pick_edge_by_id(by_arxiv[ref.arxiv_id], ref, cited_papers)
        elif ref.pmid and ref.pmid in by_pmid:
            edge = _pick_edge_by_id(by_pmid[ref.pmid], ref, cited_papers)
        # 1b. fuzzy title + year (author-corroborated when close) against the existing edges'
        # cited papers.
        if edge is None:
            edge = _match_edge_by_title(ref, titled, first_authors)
        # 1c. an unresolved raw edge for the same reference (title contained in raw_reference).
        if edge is None:
            edge = _match_raw_edge(ref, raw_edges)
        if edge is not None:
            # The matched edge gets the reference's structured fields (filled where NULL,
            # so a linked edge also carries the reference as written as its fallback display).
            # A title is never filled onto a LINKED edge unless it is essentially the cited
            # paper's own title: GROBID attaches a real DOI to table-caption biblStructs and
            # venue/boilerplate entries pair through their authors, and such a title belongs to
            # a different work than the edge's link — attaching it would mislabel the edge (the
            # linked paper's title is the display title anyway).
            fill_raw_reference_fields(edge, ref)
            if edge.raw_reference is None and ref.raw:
                edge.raw_reference = ref.raw
            stats.mentions_merged += _merge_into_edge(edge, mentions)
            stats.matched_edges += 1
            continue

        # 2. resolve the reference to a paper in the library (ids, aliases, fuzzy title).
        source_paper = _ref_source_paper(ref)
        cited: Paper | None = None
        id_points_at_other_work = False
        if not source_paper.ids.is_empty() or ref.title:
            found = await find_existing(session, source_paper)
            if (
                found is not None
                and _shares_identifier(source_paper.ids, found)
                and _titles_contradict(ref, found)
            ):
                # the identifier matches a DIFFERENT work's paper (S2/library data error: one
                # arXiv/DOI under two titles) - never attach the reference to that edge; keep
                # the reference as written (raw edge) instead
                id_points_at_other_work = True
            else:
                cited = found
        if cited is not None and cited.id == citing.id:
            stats.self_citations_skipped += 1
            continue  # self-citation: no edge
        if cited is None and not id_points_at_other_work and not source_paper.ids.is_empty():
            result = await upsert_paper(session, source_paper, discovered_from=citing.id)
            cited = result.paper
            if result.created:
                # A brand-new stub is a reference: unprocessed, not in the library, never enqueued.
                stats.stubs_created += 1
        if cited is not None:
            existing_edge = edge_by_cited_id.get(cited.id)
            if existing_edge is not None:
                # The paper was already cited through another reference: merge, never duplicate.
                fill_raw_reference_fields(existing_edge, ref)
                stats.mentions_merged += _merge_into_edge(existing_edge, mentions)
                stats.matched_edges += 1
                continue
            new_edge = Citation(
                citing_id=citing.id,
                cited_id=cited.id,
                raw_reference=ref.raw,
                sources=[GROBID_SOURCE],
                contexts=[],
            )
            session.add(new_edge)
            await session.flush()
            created_edge_ids(session).add(new_edge.id)
            # The linked edge also carries the reference as written (fallback display)
            fill_raw_reference_fields(new_edge, ref)
            edge_by_cited_id[cited.id] = new_edge
            stats.mentions_merged += _merge_into_edge(new_edge, mentions)
            stats.edges_created += 1
            continue

        # 3. unresolved, no ids: a raw citation (deduplicated by raw string / title containment).
        raw_text = ref.raw or synthesize_raw_reference(ref)
        if not raw_text:
            stats.unmatched.append(ref.key)
            continue
        existing_raw_edge = next((e for e in raw_edges if e.raw_reference == raw_text), None)
        if existing_raw_edge is None:
            existing_raw_edge = _match_raw_edge(ref, raw_edges)
        if existing_raw_edge is None:
            existing_raw_edge = _match_raw_edge_by_key(ref, raw_edges)
        if existing_raw_edge is not None:
            # Update the existing raw citation with the reference's structured fields.
            fill_raw_reference_fields(existing_raw_edge, ref)
            stats.mentions_merged += _merge_into_edge(existing_raw_edge, mentions)
            stats.matched_edges += 1
            continue
        new_raw = Citation(
            citing_id=citing.id,
            cited_id=None,
            raw_reference=raw_text,
            sources=[GROBID_SOURCE],
            contexts=[],
            # The structured fields of the raw citation (title, year, authors, venue, URL,
            # volume and pages).
            raw_title=ref.title,
            raw_year=ref.year,
            raw_authors=display_authors(ref.authors),
            raw_venue=ref.venue,
            raw_url=ref.url,
            raw_volume=ref.volume,
            raw_first_page=ref.first_page,
            raw_last_page=ref.last_page,
        )
        session.add(new_raw)
        await session.flush()
        created_edge_ids(session).add(new_raw.id)
        raw_edges.append(new_raw)
        stats.mentions_merged += _merge_into_edge(new_raw, mentions)
        stats.raw_edges_created += 1

    await session.flush()
    return stats
