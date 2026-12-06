"""Pairing of Semantic Scholar's reference list with GROBID's (R6, design §6.4 step 3).

When the paper was parsed, S2's list and GROBID's ``listBibl`` describe the same references
twice; today ~250 references are listed twice because the pairing failed. This module pairs
the entries:

1. **by identifier** (DOI lowercased, arXiv, PMID) - strong, always agrees;
2. **by normalized title** - canonical equality, main/subtitle cross-equality (GROBID dropped
   a ``"DeepCoder:"`` prefix), or one canonical title a long word-prefix of the other;
3. **by fuzzy title plus first-author surname** (canonical similarity >= 0.9 and equal
   surnames - agrees; different surnames - a *mismatch* pair, routed to the LLM check);
4. **by strong author overlap** (>= 2 shared surnames covering at least half of the smaller
   list) - damaged S2 records (ReAct as "LANGUAGE MODELS", Alpa as "This paper is included in
   the Proceedings…") pair through their authors and stay linked deterministically;
5. **short-title pairing** - an unpaired id-ful S2 entry whose title is at most three words
   pairs with the unique GROBID entry whose title starts with the same word, or whose venue or
   authors contain it ("Cursor" vs the ``cursor.com`` entry) - always a *mismatch* pair (the
   check decides whether the link is the cited work).

**Years are weak evidence**: GROBID often reads an arXiv id as the year (1909 for ALBERT, 2006
for CLIP) and published versions differ from preprints (RoFormer 2021/2024), so no rule here
looks at years.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from paperz.contracts.parsing import ParsedReference
from paperz.contracts.sources import SourceRef
from paperz.pipeline.citation_keys import author_surname
from paperz.references.identifiers import (
    is_valid_arxiv_id,
    is_valid_doi,
    is_valid_pmid,
    sanitize_external_ids,
)

__all__ = ["ReferencePair", "pair_references", "s2_title_is_short_or_venue_like"]

#: Canonical-similarity threshold for the fuzzy-title tier (same as
#: ``paperz.pipeline.references.TITLE_SIMILARITY_THRESHOLD``).
FUZZY_TITLE_SIMILARITY = 0.9

#: A long-prefix pair needs the shorter title to have at least this many words.
PREFIX_MIN_WORDS = 5

#: A short-title (<= this many words) id-ful S2 entry goes through the short-title pairing.
SHORT_TITLE_MAX_WORDS = 3

#: Minimum length of the shared first word of a short-title pairing.
SHORT_TITLE_MIN_CHARS = 4

_SUBTITLE_SEPARATORS = (":", " - ", " \u2014 ", " \u2013 ")

#: A trailing bracketed segment ("[Book Review]", "(v2)") of a title.
_BRACKET_SUFFIX_RE = re.compile(r"\s*[\[\(][^\]\)]{1,40}[\]\)]\s*$")

#: Venue/boilerplate/organization markers of an S2 entry that is not a work but a venue or an
#: institution ("The Twelfth International Conference on Learning Representations", "This paper
#: is included in the Proceedings of the 16th USENIX…", "The U.S. National Science Foundation").
_VENUE_LIKE_RES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:conference|proceedings|workshop|symposium|transactions|journal of)\b",
        r"^this paper is included in the proceedings",
        r"\bbook series\b",
        r"\b(?:foundation|institute|institutes|university|laboratories|association|society|"
        r"academy|press|committee|agency|bureau|council|centers?|corporation|company|inc\.?|"
        r"ltd\.?|gmbh)\b\.?$",
    )
)


@dataclass(frozen=True)
class ReferencePair:
    """One paired (GROBID reference, S2 entry). ``agree`` says whether the two describe the
    same work deterministically; a mismatch pair goes to the LLM check."""

    grobid_key: str
    s2_index: int
    how: str
    agree: bool


def _refs_helpers() -> tuple[Any, Any]:
    """``(canonical_title, title_similarity)`` from ``paperz.pipeline.references`` - imported
    lazily: that module imports this package's triage, so a module-level import is circular."""
    from paperz.pipeline.references import canonical_title, title_similarity

    return canonical_title, title_similarity


def _main_and_sub(title: str) -> tuple[str, str]:
    for sep in _SUBTITLE_SEPARATORS:
        idx = title.find(sep)
        if idx > 0:
            return title[:idx], title[idx + len(sep) :]
    return title, ""


def _titles_pair(a: str, b: str) -> bool:
    """Title-tier pairing: canonical equality, main/subtitle cross-equality (a dropped
    ``"Prefix:"``), or a long word-prefix. Returns False for a strict superset that is a
    different work."""
    canonical_title, _ = _refs_helpers()
    ca, cb = canonical_title(a), canonical_title(b)
    if not ca or not cb:
        return False
    if ca == cb:
        return True
    main_a, sub_a = _main_and_sub(a)
    main_b, sub_b = _main_and_sub(b)
    c_main_a, c_sub_a = canonical_title(main_a), canonical_title(sub_a)
    c_main_b, c_sub_b = canonical_title(main_b), canonical_title(sub_b)
    for x, y in (
        (c_main_a, c_main_b),
        (c_main_a, c_sub_b),
        (c_sub_a, c_main_b),
        (c_sub_a, c_sub_b),
    ):
        if x and y and x == y:
            other = c_sub_a if x == c_main_a and y == c_main_b else ""
            if other and re.search(
                r"(?i)\b(reply|comment|response|corrigendum|revisited|version|v\d+)\b", other
            ):
                continue
            return True
    shorter, longer = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    return len(shorter.split()) >= PREFIX_MIN_WORDS and longer.startswith(shorter + " ")


def _is_long_prefix(a: str, b: str) -> bool:
    canonical_title, _ = _refs_helpers()
    ca, cb = canonical_title(a), canonical_title(b)
    shorter, longer = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
    return (
        bool(shorter)
        and len(shorter.split()) >= PREFIX_MIN_WORDS
        and longer.startswith(shorter + " ")
        and shorter != longer
    )


def s2_title_is_short_or_venue_like(title: str | None) -> bool:
    """Whether an S2 entry's title is very short or generic, or looks like a venue /
    boilerplate ("The Twelfth International Conference on Learning Representations", "This
    paper is included in the Proceedings of the 16th USENIX…") - such an id-ful link that
    cannot be paired confidently goes to the LLM check."""
    if title is None:
        return True
    text = title.strip()
    if not text:
        return True
    if len(text.split()) <= SHORT_TITLE_MAX_WORDS:
        return True
    return any(pattern.search(text) for pattern in _VENUE_LIKE_RES)


def _s2_ids(ref: SourceRef) -> tuple[str | None, str | None, str | None]:
    ids = sanitize_external_ids(ref.ids)
    doi = ids.doi.lower() if ids.doi is not None and is_valid_doi(ids.doi) else None
    arxiv = ids.arxiv_id if is_valid_arxiv_id(ids.arxiv_id) else None
    pmid = ids.pmid if is_valid_pmid(ids.pmid) else None
    return doi, arxiv, pmid


def _grobid_ids(ref: ParsedReference) -> tuple[str | None, str | None, str | None]:
    doi = ref.doi.lower() if ref.doi is not None and is_valid_doi(ref.doi) else None
    arxiv = ref.arxiv_id if is_valid_arxiv_id(ref.arxiv_id) else None
    pmid = ref.pmid if is_valid_pmid(ref.pmid) else None
    return doi, arxiv, pmid


def _first_surname(names: Sequence[str]) -> str | None:
    return author_surname(names[0]).lower() if names else None


_AUTHOR_TOKEN_RE = re.compile(r"[a-z]{2,}")

#: Ordinal words that mark a *different* edition/volume of the same venue ("The Fifth PASCAL
#: Workshop..." vs "The Seventh ..."): a difference in these tokens contradicts same-work.
_ORDINAL_WORDS = frozenset(
    {
        "first",
        "second",
        "third",
        "fourth",
        "fifth",
        "sixth",
        "seventh",
        "eighth",
        "ninth",
        "tenth",
        "eleventh",
        "twelfth",
        "thirteenth",
        "fourteenth",
        "fifteenth",
        "sixteenth",
        "seventeenth",
        "eighteenth",
        "nineteenth",
        "twentieth",
        "1st",
        "2nd",
        "3rd",
        "4th",
        "5th",
        "6th",
        "7th",
        "8th",
        "9th",
    }
)
#: A numeric-ish token: digits ("2", "3"), a version ("v1", "v2"), or an ordinal word.
_NUMERIC_TOKEN_RE = re.compile(r"^(?:\d+|v\d+|[0-9]+(?:st|nd|rd|th))$", re.IGNORECASE)


def _edition_tokens(title: str) -> set[str]:
    """The edition-marking tokens of a title: digits, versions and ordinal words, lowercased."""
    return {
        token.lower()
        for token in title.split()
        if _NUMERIC_TOKEN_RE.match(token.strip(".,;:()")) or token.lower() in _ORDINAL_WORDS
    }


def _titles_edition_contradict(a: str, b: str) -> bool:
    """Whether the two titles' edition tokens contradict ("Fifth" vs "Seventh", "2" vs "3",
    "v1" vs "v2"): both carry edition markers and they differ - different works, never a
    deterministic same-work pair."""
    ea, eb = _edition_tokens(a), _edition_tokens(b)
    if not ea or not eb:
        return False
    return ea != eb


def _title_is_damaged(title: str | None) -> bool:
    """Whether a title is unusable as a work's title: missing, implausible, venue/boilerplate
    like, or a short ALL-CAPS fragment (the damaged S2 records that pair through their
    authors: ReAct as "LANGUAGE MODELS", Alpa as "This paper is included in the
    Proceedings..."). A real short title ("Visual Instruction Tuning") is NOT damaged."""
    if not title or not title.strip():
        return True
    from paperz.pipeline.reference_resolution import is_plausible_reference_title

    if not is_plausible_reference_title(title):
        return True
    if any(pattern.search(title) for pattern in _VENUE_LIKE_RES):
        return True
    words = title.split()
    if not any(c.isalpha() for c in title):
        return False
    # a very short title (<= 2 words, e.g. a stub titled "Real") is not a usable work title;
    # a 3-word ALL-CAPS fragment ("LANGUAGE MODELS") is not either - but a real 3-word title
    # ("Visual Instruction Tuning") is
    if len(words) <= 2:
        return True
    return bool(len(words) <= SHORT_TITLE_MAX_WORDS and title.upper() == title)


def _author_tokens(names: Sequence[str]) -> set[str]:
    """The lowercase alphabetic tokens (>= 2 chars) of all author names - overlap means the
    same people, even when GROBID mangled the order ("P Diederik" vs "Diederik P. Kingma")."""
    out: set[str] = set()
    for name in names:
        out.update(_AUTHOR_TOKEN_RE.findall(name.lower()))
    return out


def _years_compatible(a: int | None, b: int | None) -> bool:
    """±1 tolerance; an unknown year on either side cannot contradict the other."""
    if a is None or b is None:
        return True
    return abs(a - b) <= 1


#: Author lists longer than this are only trusted when the first authors match (which the
#: strict rule requires anyway) - huge collaboration lists produce spurious surname overlap.
HUGE_AUTHOR_LIST = 30

#: Minimum fraction of the shorter author-token list that must be shared for the strict
#: author-overlap rule (>= 50% of the shorter list).
STRICT_OVERLAP_FRACTION = 2


def _strict_author_match(
    g_authors: Sequence[str],
    g_year: int | None,
    s2_authors: Sequence[str],
    s2_year: int | None,
) -> bool:
    """The strict author rule (fix3 policy) for pairing a GROBID entry without a usable title
    with an S2 entry: first-author surname equality AND compatible year AND a substantial
    author overlap (>= 50% of the shorter token list). Lists longer than
    :data:`HUGE_AUTHOR_LIST` names only count through the first-author match, which this rule
    requires anyway - common surnames (Wu, Chen, Li) in two big lists are not evidence."""
    if not g_authors or not s2_authors:
        return False
    a = _first_surname(g_authors)
    b = _first_surname(s2_authors)
    if a is None or b is None:
        return False
    # first authors compatible: equal surnames, or each list's first author appears in the
    # other list (the two sources order the same author list differently - ReAct)
    gs, ss = _surnames(g_authors), _surnames(s2_authors)
    if a != b and a not in ss and b not in gs:
        return False
    if not _years_compatible(g_year, s2_year):
        return False
    gt, st = _author_tokens(g_authors), _author_tokens(s2_authors)
    if not gt or not st:
        return False
    shared = gt & st
    # at least 3 shared tokens (tiny 2-author lists may share both), covering >= 50% of the
    # shorter list - one common surname in a short list is not evidence
    if len(shared) < 3 and not (len(shared) >= 2 and min(len(gt), len(st)) <= 2):
        return False
    return len(shared) * STRICT_OVERLAP_FRACTION >= min(len(gt), len(st))


def _title_tier_agree(
    ref_title: str,
    ref_authors: Sequence[str],
    ref_year: int | None,
    g_title: str,
    g_authors: Sequence[str],
    g_year: int | None,
) -> bool:
    """Whether a title-tier pair (equal / prefix / subtitle titles) agrees - requires POSITIVE
    corroboration, never a bare "nothing contradicts" fallback (a short/generic title with no
    authors on either side must route to the LLM check, not attach deterministically).

    Agrees only when:
    - the edition tokens do not contradict ("Fifth" vs "Seventh", "2" vs "3", "v1" vs "v2" are
      contradictions - different works), AND
    - the canonical titles are exactly equal AND the years are compatible (a mangled GROBID
      author list - "Ydy + 19] Zhilin" for "Zhilin Yang" - must not break an exact-title
      duplicate), OR the author-name token sets overlap (positive corroboration).

    The surname-non-contradiction fallback applies ONLY to exactly-equal canonical titles; for
    prefix/subtitle pairs ("Cursor" vs "Cursor: the AI code editor") with no author overlap it
    is not enough - the pair is a mismatch and goes to the check. Same title but different
    authors and incompatible years (Frey's 2019 book vs Gewin's 2005 article "The technology
    trap") is a different work."""
    if _titles_edition_contradict(ref_title, g_title):
        return False
    canonical_title, _ = _refs_helpers()
    if canonical_title(ref_title) == canonical_title(g_title):
        # exact canonical equality: years weak (mangled author lists), but incompatible years
        # with contradicting surnames still go to the check
        if _years_compatible(ref_year, g_year):
            return True
        a = _first_surname(ref_authors)
        b = _first_surname(g_authors)
        return not (a is not None and b is not None and a != b)
    # prefix/subtitle pair: positive corroboration only
    return bool(_author_tokens(ref_authors) & _author_tokens(g_authors))


def _surnames(names: Sequence[str]) -> set[str]:
    out = set()
    for name in names:
        surname = author_surname(name)
        if surname:
            out.add(surname.lower())
    return out


#: Two usable titles with canonical similarity below this are different works (the
#: id-paired S2 record carries another work's identifier - a data error), not the same work.
TITLE_CONTRADICTION_SIMILARITY = 0.5


def titles_contradict(a: str, b: str) -> bool:
    """Whether two usable titles clearly name different works: not title-pairable (equal /
    subtitle / long prefix) and canonical similarity below
    :data:`TITLE_CONTRADICTION_SIMILARITY`. Same-work variants (preprint vs published,
    GROBID truncation) score 0.85+ and do not contradict."""
    if not a or not b or _title_is_damaged(a) or _title_is_damaged(b):
        return False
    if _titles_pair(a, b):
        return False
    canonical_title, title_similarity = _refs_helpers()
    return bool(
        title_similarity(canonical_title(a), canonical_title(b)) < TITLE_CONTRADICTION_SIMILARITY
    )


def _id_pair_agrees(g: Any, s2_ref: SourceRef) -> bool:
    """Whether an identifier pair (tier 1) agrees deterministically. S2 sometimes attaches
    ANOTHER work's DOI/arXiv to an entry (live cases: "Learning joint query interpretation"
    carrying the Modeling-Relations DOI, "The Pile" carrying the webtext-corpora arXiv, the
    fairseq entry carrying the Sennrich NMT DOI) - such a pair must not agree (it would merge
    two different works onto one edge). Agrees only when the titles do not contradict: either
    title missing/unusable, or the titles pair (equal / subtitle / long prefix / equivalent)."""
    gt, st = g.title, s2_ref.title
    if not gt or not st or _title_is_damaged(gt) or _title_is_damaged(st):
        return True
    return not titles_contradict(gt, st)


def pair_references(
    grobid_refs: Sequence[ParsedReference], s2_refs: Sequence[SourceRef]
) -> list[ReferencePair]:
    """Pair the S2 entries with the GROBID references (see the module docstring). Each entry
    appears in at most one pair; S2 order decides ties. Returns the pairs in S2 order."""
    pairs: list[ReferencePair] = []
    paired_grobid: set[str] = set()
    paired_s2: set[int] = set()

    # fix3 policy: a GROBID entry without a usable title pairs with an S2 entry on the strict
    # author rule only, and only when that S2 entry is the unique such candidate; a single
    # merely-plausible candidate may still pair as a mismatch (the LLM check decides).
    # viable candidates: strict author matches where at least one side's title is unusable
    # (a pair needs a damaged side to agree deterministically at all)
    viable_counts: dict[str, int] = {
        g.key: sum(
            1
            for r in s2_refs
            if _strict_author_match(g.authors, g.year, r.authors, r.year)
            and (_title_is_damaged(g.title) or _title_is_damaged(r.title))
        )
        for g in grobid_refs
    }

    def author_agree(g: Any, s2_ref: SourceRef) -> bool:
        """Whether an author-overlap pair agrees deterministically (fix3 policy): the strict
        author rule (first-author compatible + compatible year + >= 50% overlap of the shorter
        list) with a UNIQUE viable candidate (one whose side's title is unusable) - two
        plausible titles by the same authors are different works and go to the check."""
        return (
            _strict_author_match(g.authors, g.year, s2_ref.authors, s2_ref.year)
            and viable_counts.get(g.key, 0) == 1
        )

    def take(grobid_key: str, s2_index: int, how: str, agree: bool) -> bool:
        if grobid_key in paired_grobid or s2_index in paired_s2:
            return False
        paired_grobid.add(grobid_key)
        paired_s2.add(s2_index)
        pairs.append(ReferencePair(grobid_key, s2_index, how, agree))
        return True

    # 1. by identifier.
    grobid_by_id: dict[tuple[str, str], str] = {}
    for ref in grobid_refs:
        doi, arxiv, pmid = _grobid_ids(ref)
        if doi:
            grobid_by_id.setdefault(("doi", doi), ref.key)
        if arxiv:
            grobid_by_id.setdefault(("arxiv", arxiv), ref.key)
        if pmid:
            grobid_by_id.setdefault(("pmid", pmid), ref.key)
    grobid_by_key = {ref.key: ref for ref in grobid_refs}
    for s2_index_a, s2_ref_a in enumerate(s2_refs):
        doi, arxiv, pmid = _s2_ids(s2_ref_a)
        for kind, value in (("doi", doi), ("arxiv", arxiv), ("pmid", pmid)):
            if value is not None:
                key = grobid_by_id.get((kind, value))
                if key is not None:
                    take(key, s2_index_a, "id", _id_pair_agrees(grobid_by_key[key], s2_ref_a))
                    break

    # 2-4. title / fuzzy / author-overlap tiers, in S2 order.
    for index, s2_ref in enumerate(s2_refs):
        if index in paired_s2 or not s2_ref.title:
            continue  # ref: SourceRef here
        best_tier: tuple[str, str, bool] | None = None  # (grobid_key, how, agree)
        for g in grobid_refs:
            if g.key in paired_grobid or not g.title:
                continue
            if _titles_pair(s2_ref.title, g.title):
                agree = _title_tier_agree(
                    s2_ref.title, s2_ref.authors, s2_ref.year, g.title, g.authors, g.year
                )
                best_tier = (g.key, "title", agree)
                break  # exact/title tier wins outright
            elif _is_long_prefix(s2_ref.title, g.title):
                agree = _title_tier_agree(
                    s2_ref.title, s2_ref.authors, s2_ref.year, g.title, g.authors, g.year
                )
                if best_tier is None or best_tier[1] != "title":
                    best_tier = (g.key, "prefix", agree)
        if best_tier is not None and best_tier[1] == "title":
            take(best_tier[0], index, best_tier[1], best_tier[2])
            continue
        # fuzzy title + first-author surname
        ref_surname = author_surname(s2_ref.authors[0]) if s2_ref.authors else None
        fuzzy: tuple[str, bool] | None = None
        for g in grobid_refs:
            if g.key in paired_grobid or not g.title:
                continue
            canonical_title, title_similarity = _refs_helpers()
            sim = title_similarity(canonical_title(s2_ref.title), canonical_title(g.title))
            if sim < FUZZY_TITLE_SIMILARITY:
                continue
            g_surname = author_surname(g.authors[0]) if g.authors else None
            if not (ref_surname and g_surname):
                continue  # fuzzy needs surname corroboration
            # positive corroboration only: edition-token contradictions (Fifth vs Seventh)
            # and missing author overlap make this a mismatch, never a silent agree
            agree = _title_tier_agree(
                s2_ref.title, s2_ref.authors, s2_ref.year, g.title, g.authors, g.year
            )
            if fuzzy is None or agree:
                fuzzy = (g.key, agree)
                if agree:
                    break
        if fuzzy is not None:
            take(fuzzy[0], index, "fuzzy_surname", fuzzy[1])
            continue
        if best_tier is not None and best_tier[1] == "prefix":
            take(best_tier[0], index, best_tier[1], best_tier[2])
            continue
        # strong author overlap (fix3 policy: agrees only on the strict author rule - first
        # author surname equality + compatible year + >= 50% overlap of the shorter list - and
        # only when this S2 entry is the unique such candidate; otherwise a single plausible
        # candidate still pairs as a mismatch for the LLM check, several candidates pair not)
        s2_surnames = _surnames(s2_ref.authors)
        if len(s2_surnames) >= 2:
            for g in grobid_refs:
                if g.key in paired_grobid:
                    continue
                g_surnames = _surnames(g.authors)
                if not g_surnames:
                    continue
                shared = s2_surnames & g_surnames
                if len(shared) >= 2 and len(shared) * 2 >= min(len(s2_surnames), len(g_surnames)):
                    take(g.key, index, "author_overlap", author_agree(g, s2_ref))
                    break

    # 4b. lost-title GROBID entries: an unpaired id-ful S2 entry with authors pairs with an
    # unpaired title-less GROBID entry when their author-name tokens overlap strongly (the
    # reference GROBID lost the title of - authors are all it kept).
    for s2_index_b, s2_ref_b in enumerate(s2_refs):
        if s2_index_b in paired_s2 or s2_ref_b.ids.is_empty() or len(s2_ref_b.authors) < 2:
            continue
        s2_tokens = _author_tokens(s2_ref_b.authors)
        if len(s2_tokens) < 3:
            continue
        for g in grobid_refs:
            if g.key in paired_grobid or g.title or len(g.authors) < 2:
                continue
            g_tokens = _author_tokens(g.authors)
            shared = s2_tokens & g_tokens
            if len(shared) >= 3 and len(shared) * 2 >= min(len(s2_tokens), len(g_tokens)):
                # fix3 policy: a title-less GROBID entry agrees only on the strict author rule
                # with a unique viable candidate; otherwise the pair is a mismatch (check)
                take(g.key, s2_index_b, "author_overlap", author_agree(g, s2_ref_b))
                break

    # 5. short-title pairing for the remaining id-ful S2 entries.
    for s2_index_e, s2_ref_e in enumerate(s2_refs):
        if s2_index_e in paired_s2 or s2_ref_e.ids.is_empty() or not s2_ref_e.title:
            continue
        ref_title = s2_ref_e.title
        words = ref_title.split()
        if len(words) > SHORT_TITLE_MAX_WORDS:
            continue
        first = words[0].strip(".,;:()").lower()
        if len(first) < SHORT_TITLE_MIN_CHARS:
            continue
        scored: list[tuple[int, str]] = []  # (score, grobid key); higher is a better match
        for g in grobid_refs:
            if g.key in paired_grobid:
                continue
            g_title = (g.title or "").lower()
            g_venue = (g.venue or "").lower()
            full = ref_title.strip().lower()
            score = 0
            if g_title.startswith(first) or (not g_title and g_venue.startswith(first)):
                score = 3  # the title (or the venue of a title-less entry) starts with it
            elif g_venue.startswith(first) or g_venue.find(full) >= 0:
                score = 2  # the venue carries it
            elif any(first in a.lower() for a in g.authors):
                score = 1  # an author name carries it
            if score:
                scored.append((score, g.key))
        if scored:
            best_score = max(score for score, _ in scored)
            best_keys = [key for score, key in scored if score == best_score]
            if len(best_keys) == 1:
                take(best_keys[0], s2_index_e, "short_title", False)

    # 5b. strong author overlap for the still-unpaired entries: an unpaired GROBID reference
    # (lost title, or a short title like "T5x") pairs with an S2 entry whose author-name tokens
    # overlap strongly (>= 3 shared tokens covering at least half of the smaller list).
    for g in grobid_refs:
        if g.key in paired_grobid or len(g.authors) < 2:
            continue
        g_tokens = _author_tokens(g.authors)
        if len(g_tokens) < 3:
            continue
        best_overlap: tuple[int, float, int] | None = None  # (shared count, fraction, s2 index)
        for s2_index_b, s2_ref_b in enumerate(s2_refs):
            if len(s2_ref_b.authors) < 2:
                continue
            s2_tokens = _author_tokens(s2_ref_b.authors)
            shared = s2_tokens & g_tokens
            if len(shared) < 3 or len(shared) * 2 < len(g_tokens):
                continue
            fraction = len(shared) / len(g_tokens)
            candidate = (len(shared), fraction, s2_index_b)
            if best_overlap is None or (candidate[0], candidate[1]) > (
                best_overlap[0],
                best_overlap[1],
            ):
                best_overlap = candidate
        if best_overlap is not None:
            # fix3 policy: agree only on the strict author rule with a unique candidate; a
            # single plausible candidate pairs as a mismatch (LLM check), several pair not.
            # (Several GROBID entries may share one S2 entry - a lost-title duplicate of a
            # titled entry - so the pair is appended directly, but never with agree=True
            # unless the strict rule uniquely identifies it.)
            s2_best = s2_refs[best_overlap[2]]
            paired_grobid.add(g.key)
            if best_overlap[2] not in paired_s2:
                paired_s2.add(best_overlap[2])
            pairs.append(
                ReferencePair(g.key, best_overlap[2], "author_overlap", author_agree(g, s2_best))
            )

    # 5c. reverse short-title pairing: an unpaired GROBID entry with a short title (<= 3 words)
    # pairs with the unique unpaired id-ful S2 entry whose title contains that word ("T5x").
    for g in grobid_refs:
        if g.key in paired_grobid or not g.title:
            continue
        words = g.title.split()
        if len(words) > SHORT_TITLE_MAX_WORDS:
            continue
        first = words[0].strip(".,;:()").lower()
        if len(first) < 3:
            continue
        pattern = re.compile(rf"\b{re.escape(first)}\b", re.IGNORECASE)
        matches = [
            index
            for index, ref in enumerate(s2_refs)
            if index not in paired_s2
            and not ref.ids.is_empty()
            and ref.title
            and pattern.search(ref.title)
        ]
        if len(matches) == 1:
            s2_match = s2_refs[matches[0]]
            # agree only when the S2 title is specific (the short GROBID title is its tag, e.g.
            # "T5x" in "Scaling Up Models and Data with t5x and seqio"); a short/generic S2
            # title routes to the check instead
            agree = bool(s2_match.title and len(s2_match.title.split()) >= 5)
            take(g.key, matches[0], "short_title", agree)

    # 6. duplicate S2 entries: an unpaired S2 entry whose title is essentially the title of an
    # already-paired GROBID reference joins that pair (S2 lists the same work more than once;
    # the reconciliation merges them into one edge).
    canonical_title, _ = _refs_helpers()
    paired_keys = {p.grobid_key for p in pairs}
    for s2_index_c, s2_ref_c in enumerate(s2_refs):
        if s2_index_c in paired_s2 or not s2_ref_c.title:
            continue
        wanted = canonical_title(s2_ref_c.title)
        # a trailing "[Book Review]"-style bracket suffix does not make a different title
        wanted_stripped = canonical_title(_BRACKET_SUFFIX_RE.sub("", s2_ref_c.title))
        if len(wanted) < 8 and len(wanted_stripped) < 8:
            continue
        for g in grobid_refs:
            if g.key not in paired_keys or not g.title:
                continue
            g_canon = canonical_title(g.title)
            if g_canon in (wanted, wanted_stripped) or _titles_pair(s2_ref_c.title, g.title):
                pairs.append(ReferencePair(g.key, s2_index_c, "title", True))
                paired_s2.add(s2_index_c)
                break

    pairs.sort(key=lambda p: p.s2_index)
    return pairs
