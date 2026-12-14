"""The parsing-artifact triage of GROBID references (design §6.4 step 3).

Extends the table-fragment rule. Live failures found while building this: results-table rows
(``† Codex, +5``, ``Claude Opus 5.5 Claude Code † +4``, model names like ``Qwen3-VL-Emb-8B``,
``Llava-Hr-X-13b ( Luo``), appendix prompt text ("Do not mention DataAgentBench…", "Keep the
instruction block between 120 and 450 words"), section text ("4 Controlled Ablations and the
Crutch-to-Cage Interaction Test…") and author-contribution lists ("Yiyou Sun 1 , Xinyang Han 1
, …"). Genuine references whose title GROBID lost are kept - several authors, or one
name-shaped author plus a year and a venue (the Martin 1988 case: "K A C Martin", 1988,
"Q. J. Exp. Physiol." — the four-token initial list fails :func:`person_like_author`, so the
year+venue rule uses the looser :func:`loose_person_like_author`), or an arXiv id, or a URL.

:func:`triage_grobid_reference` returns a deterministic decision: ``DROP`` for clear artifacts,
``GRAY`` for borderline entries (routed to the LLM check by the caller), ``KEEP`` otherwise. A
decision is **never wrong by design**: anything with a strong identity (a valid identifier, a
URL, a plausible title with authors or year) is kept, and the title-based artifact rules only
fire on entries with no authors and no year at all, so a real reference (which always carries
authors, a year, an id or a link) survives them.

The TEI parser (:mod:`paperz.parsing.tei`) drops the clearest table fragments at extraction
time and invalid identifiers via :mod:`paperz.references.identifiers`; this module classifies
what survives, so the eval fixtures (addressed by GROBID's ``xml:id``) and the re-derivation
devtool see the same decisions.
"""

import re
from enum import StrEnum
from typing import Any

from paperz.contracts.parsing import ParsedReference
from paperz.references.identifiers import (
    is_valid_arxiv_id,
    is_valid_doi,
    is_valid_pmid,
)


# Imported lazily inside the functions: paperz.parsing.tei and paperz.pipeline.references both
# import from the references package, so a module-level import here would be circular.
def _tei_helpers() -> tuple[Any, Any, Any]:
    from paperz.parsing.tei import looks_like_table_row
    from paperz.pipeline.reference_resolution import is_plausible_reference_title
    from paperz.pipeline.references import looks_like_author_list

    return looks_like_table_row, is_plausible_reference_title, looks_like_author_list


__all__ = [
    "ArtifactDecision",
    "artifact_titled",
    "kept_by_year_venue_rule",
    "looks_like_contribution_list",
    "looks_like_instruction_text",
    "loose_person_like_author",
    "person_like_author",
    "triage_grobid_reference",
]


class ArtifactDecision(StrEnum):
    """The deterministic triage of one GROBID reference."""

    DROP = "drop"
    """A clear parsing artifact (table row, caption, appendix text, contribution list): no
    edge."""
    GRAY = "gray"
    """Borderline: not clearly an artifact, not clearly a reference - the LLM check decides."""
    KEEP = "keep"
    """A reference (possibly with a lost title): the normal edge path applies."""


# --- person-like author names -------------------------------------------------------------

#: A capitalized name word ("Efron", "O'Brien", "Smith-Jones"), an initial ("J", "R.J.") or a
#: lowercase name particle ("van", "de"); a token starting with a single letter + hyphen
#: ("C-Radiov") or containing any other symbol/digit is not a name token.
_NAME_WORD_RE = re.compile(r"^[A-Z][A-Za-z'" + chr(0x2019) + r"\-]*\.?$")
_INITIALS_RE = re.compile(r"^[A-Z]\.?$|^(?:[A-Z]\.)+[A-Z]?$")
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
    }
)
_BAD_NAME_TOKEN_RE = re.compile(r"[^A-Za-z'" + chr(0x2019) + r"\-.]")
#: A token starting with a single letter + hyphen ("C-Radiov"): a model tag, not a name.
_TAG_TOKEN_RE = re.compile(r"^[A-Z]-")


def person_like_author(name: str) -> bool:
    """Whether ``name`` looks like a person's name (as opposed to a table cell such as
    ``† Codex``, ``+5``, ``B ( Liu`` or ``C-Radiov``): 1-3 tokens, each an initial, a
    capitalized name word or a name particle, with no digits or other symbols, and - for a
    single-token name - at least 3 characters (``Pi``, ``A`` are table cells, not names)."""
    tokens = name.split()
    if not 1 <= len(tokens) <= 3:
        return False
    for token in tokens:
        if _BAD_NAME_TOKEN_RE.search(token) or _TAG_TOKEN_RE.match(token):
            return False
        if _INITIALS_RE.match(token) or _NAME_WORD_RE.match(token):
            continue
        if token.lower() in _NAME_PARTICLES:
            continue
        return False
    return not (len(tokens) == 1 and len(tokens[0]) < 3)


#: How many tokens a looser name-shape check accepts: a full initial list plus surname
#: ("K A C Martin" has four tokens but is a person, unlike a table cell).
_MAX_LOOSE_NAME_TOKENS = 5


def loose_person_like_author(name: str) -> bool:
    """A looser person-name check used by the year+venue triage rule: up to
    :data:`_MAX_LOOSE_NAME_TOKENS` tokens (an initial list such as ``K A C`` plus the surname
    ``Martin``), each an initial, a capitalized name word or a name particle, with no digits or
    other symbols. ``"K A C Martin"`` passes; ``"† Codex"``, ``"+5"``, ``"C-Radiov"`` do not."""
    tokens = name.split()
    if not 1 <= len(tokens) <= _MAX_LOOSE_NAME_TOKENS:
        return False
    for token in tokens:
        if _BAD_NAME_TOKEN_RE.search(token) or _TAG_TOKEN_RE.match(token):
            return False
        if _INITIALS_RE.match(token) or _NAME_WORD_RE.match(token):
            continue
        if token.lower() in _NAME_PARTICLES:
            continue
        return False
    return not (len(tokens) == 1 and len(tokens[0]) < 3)


# --- title-shaped artifacts ----------------------------------------------------------------

#: "Yiyou Sun 1 , Xinyang Han 1 , …" - a "Firstname Lastname <superscript>" name, twice or more.
_CONTRIBUTION_NAME_RE = re.compile(
    r"\b[A-Z][A-Za-z'" + chr(0x2019) + r"\-]+ [A-Z][A-Za-z'" + chr(0x2019) + r"\-]+ ?\d{1,2}\b"
)

#: Words an appendix instruction block starts with ("Do not mention …", "Keep the instruction
#: block between 120 and 450 words", "Primary objective: …").
_INSTRUCTION_START_WORDS = frozenset(
    {
        "do",
        "use",
        "keep",
        "avoid",
        "prefer",
        "end",
        "start",
        "remove",
        "honor",
        "honour",
        "design",
        "separate",
        "specify",
        "generalize",
        "minimize",
        "maximize",
        "return",
        "read",
        "inspect",
        "execute",
        "verify",
        "treat",
        "ensure",
        "make",
        "when",
        "before",
        "primary",
        "for",
        "if",
    }
)
_LEADING_NOISE_RE = re.compile(
    "^[\\s\\[\\]\\d.,;:()+\\-*" + chr(0x2020) + chr(0x2021) + chr(0x00A7) + "|]+"
)
#: A token carrying a digit or a comparison/footnote symbol - a table cell or model tag.
_DIGIT_OR_SYMBOL_TOKEN_RE = re.compile(
    "[\\d" + chr(0x2020) + chr(0x2021) + chr(0x00A7) + chr(0x00B1) + chr(0x00B5) + "]"
)


def looks_like_contribution_list(text: str) -> bool:
    """Whether ``text`` is an author-contribution list from an appendix ("Yiyou Sun 1 ,
    Xinyang Han 1 , …"): at least two "Firstname Lastname <number>" names."""
    return len(_CONTRIBUTION_NAME_RE.findall(text)) >= 2


def looks_like_instruction_text(text: str) -> bool:
    """Whether ``text`` starts like an appendix prompt instruction ("Do not mention …", "Keep
    the instruction block between 120 and 450 words", "Primary objective: …"): its first real
    word is one of :data:`_INSTRUCTION_START_WORDS`."""
    first = _LEADING_NOISE_RE.sub("", text).split()
    if not first:
        return False
    return first[0].lower().strip(".,;:") in _INSTRUCTION_START_WORDS


def _has_digit_or_symbol_token(text: str) -> bool:
    return any(_DIGIT_OR_SYMBOL_TOKEN_RE.search(token) for token in text.split())


#: A table/figure/appendix caption as a biblStruct title ("Table 10: The results of ...",
#: "Fig. 3 ...", "Appendix A ...") - GROBID attaches the neighbouring reference's authors,
#: year and DOI to these, so they are artifacts regardless of any id.
_CAPTION_TITLE_RE = re.compile(
    r"^(?:table|tab|fig(?:ure)?|appendix|supplement|supp)\.?\s*\d+\b", re.IGNORECASE
)


def artifact_titled(ref: ParsedReference) -> bool:
    """Whether the reference's title is artifact-ish: a table row / caption, an instruction
    fragment, a contribution list, or otherwise implausible as a title. GROBID attaches a real
    DOI to table-caption biblStructs, so an id alone is not identity — such a title must never
    be filled onto a linked edge (the surviving sibling reference fills it instead)."""
    title = (ref.title or "").strip()
    if not title:
        return False
    looks_like_table_row, is_plausible_reference_title, _author_list = _tei_helpers()
    if _CAPTION_TITLE_RE.match(title):
        return True
    if looks_like_table_row(title) or looks_like_contribution_list(title):
        return True
    if looks_like_instruction_text(title):
        return True
    return not is_plausible_reference_title(title)


def kept_by_year_venue_rule(ref: ParsedReference) -> bool:
    """Whether ``ref`` is a title-less reference that only the year+venue rule keeps: no valid
    identifier, no URL, no title, no raw string, fewer than two person-like authors, but a year,
    a venue and a name-shaped author ("K A C Martin", 1988, "Q. J. Exp. Physiol." vol 73 — four
    tokens fail :func:`person_like_author`). Such references were dropped as table rows before
    the rule existed; the reference-details backfill re-creates exactly these and no others."""
    if is_valid_doi(ref.doi) or is_valid_arxiv_id(ref.arxiv_id) or is_valid_pmid(ref.pmid):
        return False
    if ref.url or (ref.title or "").strip() or ref.raw:
        return False
    authors = [a for a in ref.authors if a and a.strip()]
    if sum(1 for a in authors if person_like_author(a)) >= 2:
        return False
    return (
        ref.year is not None
        and bool((ref.venue or "").strip())
        and any(loose_person_like_author(a) for a in authors)
    )


def triage_grobid_reference(ref: ParsedReference) -> ArtifactDecision:
    """The deterministic triage of one parsed GROBID reference (see the module docstring).

    ``ref`` is expected to carry only valid identifiers (the TEI parser already dropped
    invalid ones); the checks here re-validate defensively.
    """
    has_id = is_valid_doi(ref.doi) or is_valid_arxiv_id(ref.arxiv_id) or is_valid_pmid(ref.pmid)
    if has_id or ref.url:
        return ArtifactDecision.KEEP  # a link or an identifier: never a table fragment
    title = (ref.title or "").strip()
    authors = [a for a in ref.authors if a and a.strip()]
    person_authors = [a for a in authors if person_like_author(a)]
    has_authors = bool(person_authors)
    has_year = ref.year is not None

    looks_like_table_row, is_plausible_reference_title, _author_list = _tei_helpers()
    if not title:
        # No title: a genuine reference GROBID lost the title of keeps its authors (usually
        # several, e.g. "J Bai, S Bai, Y Chu", or one author plus a year and a venue), or its raw
        # string; a table row keeps symbols, model tags or a single bare cell ("Pi", "A").
        if ref.raw:
            return ArtifactDecision.KEEP
        if len(person_authors) >= 2:
            return ArtifactDecision.KEEP
        if kept_by_year_venue_rule(ref):
            return ArtifactDecision.KEEP
        return ArtifactDecision.DROP

    # A title is present. Title-shaped artifacts only fire without authors and year, so a
    # real reference (authors, year, id or URL) always survives them.
    if looks_like_table_row(title):
        return ArtifactDecision.DROP
    if looks_like_contribution_list(title):
        # an appendix author-contribution list ("Yiyou Sun 1 , Xinyang Han 1 , …") - a bare
        # author list without superscripts is a reference (names move to authors), kept
        return ArtifactDecision.DROP
    if not has_authors and not has_year:
        if looks_like_instruction_text(title):
            return ArtifactDecision.DROP
        if not is_plausible_reference_title(title):
            return ArtifactDecision.DROP
        if _has_digit_or_symbol_token(title):
            return ArtifactDecision.DROP  # a table cell / model tag ("Codex †", "… N = 105 …")
        if (ref.venue or "").strip() == title:
            # GROBID duplicated the same string into title and venue (a monogr-only biblStruct):
            # a table cell or subject-list row ("College Chemistry"), not a reference.
            return ArtifactDecision.DROP
        return ArtifactDecision.GRAY  # a plausible title with no other identity at all
    return ArtifactDecision.KEEP
