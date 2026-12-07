"""The written reference behind an S2 link check (R6b).

A ``link_check`` is an S2 link (short/generic or venue-like title, no confident pairing) whose
``reference_json`` used to be the S2 entry itself, so the LLM could only compare the entry with
itself and rubber-stamped ``same_work``. This module finds the **written reference(s)** of the
same citing paper that the link may stand for: the GROBID entries scored against the S2 entry by

- title equality after stripping a leading article ("A bitter lesson." vs "The bitter lesson"),
  else canonical sequence / token-set similarity;
- distinctive words of the S2 entry's title occurring in the written entry's title, venue, URL or
  authors ("Google" vs an entry authored by "Google Gemini" with a ``google.com`` URL);
- shared author surnames, and a weak year bonus (years are weak evidence, never a penalty).

The builders here are the **production payload builders**: the parse/devtool path
(:func:`paperz.references.reconcile.reconcile_s2_edges`,
:func:`paperz.pipeline.references.apply_grobid_references`) and the eval devtool
(``paperz.devtools.reference_eval``) both call them, so the eval exercises exactly the payloads
the live ``check_references`` sub-step sends.

Payload shape (all optional keys sit next to the usual ``title``/``authors``/... view fields):

- ``written_candidates``: views of the other plausible written entries (top 2-3 in total,
  primary first);
- ``contexts``: the in-text citation sentences of those written entries (plus the S2 entry's
  own contexts when there is no written evidence);
- ``no_written_evidence``: explicit marker when no written entry is plausible - the prompt then
  judges the candidate's plausibility against the citing paper on its own;
- ``strong_written_match`` (R6c): the primary written entry's title is equivalent or
  near-equivalent to the S2 entry's title (the guard threshold
  :data:`STRONG_TITLE_SIMILARITY`) - only such an entry can contradict the candidate.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from paperz.contracts.parsing import ParsedDocument, ParsedReference
from paperz.contracts.sources import SourceRef
from paperz.pipeline.citation_keys import author_surname
from paperz.references.checks import reference_view_from_parsed, reference_view_from_source_ref
from paperz.references.triage import Plan, S2PlanItem

__all__ = [
    "GENERIC_TITLE_MAX_WORDS",
    "MAX_WRITTEN_CANDIDATES",
    "STRONG_TITLE_SIMILARITY",
    "WRITTEN_CANDIDATE_FLOOR",
    "CheckPayloads",
    "contexts_for_keys",
    "generic_candidate_title",
    "grobid_check_payloads",
    "s2_check_payloads",
    "score_written_candidate",
    "strip_leading_article",
    "strong_title_match",
    "written_candidates_for",
]

#: How many written entries a check payload carries at most (primary + alternatives).
MAX_WRITTEN_CANDIDATES = 3

#: Minimum score for a written entry to count as a plausible candidate at all.
WRITTEN_CANDIDATE_FLOOR = 0.7

#: Title similarity at or above which a written entry counts as a **strong** (equivalent or
#: near-equivalent) title match of an S2 entry (R6c). This is the guard threshold of a
#: ``contradicting_written_entry`` unlink in :mod:`paperz.references.apply` - the same
#: threshold the scorer's top title tier (:data:`_TITLE_SIM_090`) uses, so a written entry that
#: scored the top tier (or an article-stripped title equality) is exactly a strong match.
STRONG_TITLE_SIMILARITY = 0.9

#: Generic words that never make a written entry a plausible candidate on their own (venue and
#: academic boilerplate: an ICLR proceedings title must not "match" every ML entry). The venue
#: field is not searched at all: an S2 entry that is a proceedings volume must not match every
#: paper published in it.
_WORD_HIT_STOPWORDS = frozenset(
    {
        "and",
        "the",
        "for",
        "with",
        "from",
        "that",
        "this",
        "learning",
        "representations",
        "conference",
        "international",
        "proceedings",
        "workshop",
        "symposium",
        "transactions",
        "journal",
        "papers",
        "paper",
        "volume",
        "press",
    }
)

_WORD_RE = re.compile(r"[a-z][a-z0-9'-]{3,}")

#: Score weights.
_TITLE_EXACT = 3.0
_TITLE_PHRASE = 2.5
_TITLE_SIM_090 = 2.5
_TITLE_SIM_075 = 1.75
_TITLE_SIM_060 = 1.25
_TITLE_SIM_045 = 0.75
_WORD_HIT = 0.7
_WORD_HIT_CAP = 2.0
_SURNAME = 0.5
_SURNAME_CAP = 1.5
_YEAR_BONUS = 0.5
_YEAR_TOLERANCE = 2

_LEADING_ARTICLES = ("the ", "a ", "an ")


def _refs_helpers() -> tuple[Any, Any]:
    """``(canonical_title, title_similarity)`` from ``paperz.pipeline.references`` - imported
    lazily: that module imports this package (the payload builders), so a module-level import
    is circular (same trick as ``paperz.references.pairing``)."""
    from paperz.pipeline.references import canonical_title, title_similarity

    return canonical_title, title_similarity


def strip_leading_article(canonical: str) -> str:
    """A canonical title without its leading article ("the bitter lesson" -> "bitter lesson"), so
    "A bitter lesson." and "The bitter lesson" compare equal."""
    for article in _LEADING_ARTICLES:
        if canonical.startswith(article):
            return canonical[len(article) :]
    return canonical


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in _WORD_RE.findall(text.lower())
        if token not in _WORD_HIT_STOPWORDS and not token.isdigit()
    }


def _dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return 2.0 * len(a & b) / (len(a) + len(b))


def _surnames(names: Sequence[str]) -> set[str]:
    out: set[str] = set()
    for name in names:
        surname = author_surname(name)
        if surname and surname != "anon":
            out.add(surname.lower())
    return out


def _title_similarity(a: str, b: str) -> float:
    """The canonical-sequence similarity of two titles, floored by their token-set (Dice)
    similarity - the one title comparison the scorer and the strong-match guard share."""
    canonical_title, title_similarity = _refs_helpers()
    ca, cb = canonical_title(a), canonical_title(b)
    if not ca or not cb:
        return 0.0
    return float(max(title_similarity(ca, cb), _dice(_tokens(ca), _tokens(cb))))


def strong_title_match(written_title: str | None, candidate_title: str | None) -> bool:
    """R6c: whether the written entry's title is **equivalent or near-equivalent** to the
    candidate's (article-stripped equality, or title similarity >= :data:`STRONG_TITLE_SIMILARITY`)
    - the deterministic guard of a ``contradicting_written_entry`` unlink
    (:mod:`paperz.references.apply` uses this on the payload titles)."""
    if not written_title or not candidate_title:
        return False
    canonical_title, _ = _refs_helpers()
    ca, cb = canonical_title(written_title), canonical_title(candidate_title)
    if not ca or not cb:
        return False
    return (
        ca == cb
        or strip_leading_article(ca) == strip_leading_article(cb)
        or _title_similarity(written_title, candidate_title) >= STRONG_TITLE_SIMILARITY
    )


#: A Semantic Scholar candidate whose title has at most this many words is a **generic record**
#: ("Anomaly", "Google", "Cursor", "SIGNATURE VERIFICATION"): an encyclopedia entry, a book
#: chapter or a placeholder that S2 matched to a specific reference (R9).
GENERIC_TITLE_MAX_WORDS = 2

_TITLE_WORD_RE = re.compile(r"[0-9a-z]+")


def generic_candidate_title(title: str | None) -> bool:
    """R9: whether an S2 candidate's title is a generic record title (at most
    :data:`GENERIC_TITLE_MAX_WORDS` words). Together with the model's ``implausible_candidate``
    basis and the absence of an arXiv id, this is the deterministic guard that lets a
    ``pair_mismatch`` remove the S2 link (:mod:`paperz.references.apply`); a specific title
    ("GPT-4 Technical Report", "Perceiver IO: ...") is never generic."""
    if not title:
        return False
    words = _TITLE_WORD_RE.findall(title.lower())
    return 0 < len(words) <= GENERIC_TITLE_MAX_WORDS


def score_written_candidate(g: ParsedReference, s2: SourceRef) -> float:
    """How plausibly the written GROBID entry ``g`` is the work the S2 entry ``s2`` stands for
    (see the module docstring for the signals). Years are weak evidence: a bonus when close,
    never a penalty."""
    canonical_title, _ = _refs_helpers()
    score = 0.0
    if g.title and s2.title:
        ca, cb = canonical_title(g.title), canonical_title(s2.title)
        if ca and cb and (ca == cb or strip_leading_article(ca) == strip_leading_article(cb)):
            score += _TITLE_EXACT
        else:
            sim = _title_similarity(g.title, s2.title)
            if sim >= 0.9:
                score += _TITLE_SIM_090
            elif sim >= 0.75:
                score += _TITLE_SIM_075
            elif sim >= 0.6:
                score += _TITLE_SIM_060
            elif sim >= 0.45:
                score += _TITLE_SIM_045
    # the S2 entry's title as a phrase occurring in the written entry's title, URL or authors:
    # "Representation Learning" inside "...deep representation learning" (multi-word needles only)
    if s2.title:
        needle = strip_leading_article(canonical_title(s2.title))
        if needle and len(needle.split()) >= 2:
            parts = [g.title or "", g.url or "", " ".join(g.authors)]
            if any(needle in canonical_title(part) for part in parts if part):
                score += _TITLE_PHRASE
    # distinctive words of the S2 entry's title occurring in the written entry (title, URL or
    # authors - never the venue): "Google" vs an entry authored by "Google Gemini" at a
    # google.com URL
    if s2.title:
        haystack = " ".join([g.title or "", g.url or "", *g.authors]).lower()
        hits = 0
        for token in _tokens(s2.title):
            if re.search(rf"\b{re.escape(token)}\b", haystack):
                hits += 1
        score += min(_WORD_HIT_CAP, _WORD_HIT * hits)
    shared = _surnames(g.authors) & _surnames(s2.authors)
    if shared:
        score += min(_SURNAME_CAP, _SURNAME * len(shared))
    if g.year is not None and s2.year is not None and abs(g.year - s2.year) <= _YEAR_TOLERANCE:
        score += _YEAR_BONUS
    return score


def written_candidates_for(
    plan: Plan, s2_item: S2PlanItem, *, exclude_key: str | None = None
) -> list[ParsedReference]:
    """The best written GROBID entries that the S2 entry may stand for (top
    :data:`MAX_WRITTEN_CANDIDATES`, score >= :data:`WRITTEN_CANDIDATE_FLOOR`), in plan order on
    ties. Dropped artifacts never count; ``exclude_key`` skips the entry already used as the
    pair's reference."""
    scored: list[tuple[float, int, ParsedReference]] = []
    for position, grobid_item in enumerate(plan.grobid):
        if grobid_item.drop or grobid_item.key == exclude_key:
            continue
        score = score_written_candidate(grobid_item.ref, s2_item.ref)
        if score >= WRITTEN_CANDIDATE_FLOOR:
            scored.append((score, position, grobid_item.ref))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return [ref for _, _, ref in scored[:MAX_WRITTEN_CANDIDATES]]


def contexts_for_keys(doc: ParsedDocument, keys: Sequence[str], *, limit: int = 3) -> list[str]:
    """The in-text citation sentences of the given GROBID reference keys (plan order, deduplicated,
    capped at ``limit``)."""
    wanted = set(keys)
    out: list[str] = []
    seen: set[str] = set()
    for mention in doc.mentions:
        if mention.reference_key not in wanted:
            continue
        sentence = mention.sentence.strip()
        if sentence and sentence not in seen:
            seen.add(sentence)
            out.append(sentence)
            if len(out) >= limit:
                break
    return out


@dataclass(frozen=True)
class CheckPayloads:
    """The payloads of one check item, as the production builders produce them."""

    reference_json: dict[str, Any]
    candidate_json: dict[str, Any] | None
    #: The GROBID keys the reference side came from (primary first) - the eval asserts the labels'
    #: ``same_as`` against these; not sent to the LLM.
    written_keys: list[str] = field(default_factory=list)


def _view_of(ref: ParsedReference) -> dict[str, Any]:
    view = reference_view_from_parsed(ref)
    view["grobid_key"] = f"grobid:{ref.key}"
    return view


def s2_check_payloads(
    plan: Plan,
    doc: ParsedDocument,
    item: S2PlanItem,
    *,
    stub_view: dict[str, Any] | None,
) -> CheckPayloads:
    """The payloads of one S2-side check item (``link_check`` or ``pair_mismatch``) - the exact
    builder the live sub-step's rows carry. ``stub_view`` is the linked stub's view when the
    database has one (the parse/devtool path), else ``None`` (the eval: the candidate is then the
    S2 entry's own view)."""
    candidate_json: dict[str, Any] | None = (
        stub_view if stub_view is not None else reference_view_from_source_ref(item.ref)
    )
    if item.pair is not None:
        # pair_mismatch: the reference as written is the pair's GROBID entry; the other plausible
        # written entries ride along as alternatives
        grobid_item = next((g for g in plan.grobid if g.key == item.pair.grobid_key), None)
        if grobid_item is not None:
            reference_json = _view_of(grobid_item.ref)
            reference_json["strong_written_match"] = strong_title_match(
                grobid_item.ref.title, item.ref.title
            )
            written_keys = [f"grobid:{grobid_item.key}"]
        else:
            reference_json = reference_view_from_source_ref(item.ref)
            written_keys = []
        alternatives = written_candidates_for(plan, item, exclude_key=item.pair.grobid_key)
        if alternatives:
            reference_json["written_candidates"] = [_view_of(ref) for ref in alternatives]
            written_keys.extend(f"grobid:{ref.key}" for ref in alternatives)
        contexts = contexts_for_keys(
            doc, [item.pair.grobid_key, *(ref.key for ref in alternatives)]
        )
        if contexts:
            reference_json["contexts"] = contexts
        return CheckPayloads(
            reference_json=reference_json,
            candidate_json=candidate_json,
            written_keys=written_keys,
        )
    # link_check: the reference as written is the best written candidate the paper has - when
    # there is one the item is effectively a pair_mismatch with a richer payload
    candidates = written_candidates_for(plan, item)
    if candidates:
        reference_json = _view_of(candidates[0])
        reference_json["strong_written_match"] = strong_title_match(
            candidates[0].title, item.ref.title
        )
        written_keys = [f"grobid:{candidates[0].key}"]
        if len(candidates) > 1:
            reference_json["written_candidates"] = [_view_of(ref) for ref in candidates[1:]]
            written_keys.extend(f"grobid:{ref.key}" for ref in candidates[1:])
        contexts = contexts_for_keys(doc, [ref.key for ref in candidates])
        if contexts:
            reference_json["contexts"] = contexts
        return CheckPayloads(
            reference_json=reference_json,
            candidate_json=candidate_json,
            written_keys=written_keys,
        )
    # no written evidence at all: say so explicitly; the prompt judges the candidate's
    # plausibility against the citing paper on its own
    reference_json = reference_view_from_source_ref(item.ref)
    reference_json["no_written_evidence"] = True
    if item.ref.contexts:
        reference_json["contexts"] = list(item.ref.contexts)[:3]
    return CheckPayloads(
        reference_json=reference_json, candidate_json=candidate_json, written_keys=[]
    )


def grobid_check_payloads(plan: Plan, item: Any) -> CheckPayloads:
    """The payloads of one GROBID-side check item (a gray artifact; its S2 pair entry, when any,
    is the candidate)."""
    reference_json = reference_view_from_parsed(item.ref)
    reference_json["grobid_key"] = f"grobid:{item.ref.key}"
    candidate_json: dict[str, Any] | None = None
    if item.pair is not None:
        s2_item = next((s for s in plan.s2 if s.index == item.pair.s2_index), None)
        if s2_item is not None:
            candidate_json = reference_view_from_source_ref(s2_item.ref)
    return CheckPayloads(
        reference_json=reference_json,
        candidate_json=candidate_json,
        written_keys=[f"grobid:{item.ref.key}"],
    )
