"""Section-kind heuristics for GROBID ``<div><head>`` headings (design §4.2, §6.4 step 2).

GROBID gives each body section a ``<div>`` with a ``<head>`` whose ``n`` attribute carries the
numbering ("2.1") when it recognized one; the heading text itself sometimes carries the number
("2.1 Methods") and sometimes none ("LTR & No NSP:"). :func:`classify_heading` maps the heading
text to a :class:`~paperz.contracts.domain.SectionKind`, and :func:`is_fragment_head` detects
heads that are not real headings at all (see below).

Decisions (documented because the enum has fewer kinds than papers have section names):

- "Related work", "Background", "Prior work", "Preliminaries", "Overview" and "Motivation" are
  **intro**, not ``other``: they are introductory material and ``SectionKind`` has no dedicated
  slot for them.
- "Experiments", "Evaluation", "Ablation studies", "Findings", "Case studies" are **results**
  (they report outcomes), while "Experimental setup/procedures/design" are **methods** — the
  patterns below use word boundaries, so ``experiments`` does not match "experimental".
- "Results and Discussion" is **results** (results come first in the heading); "Discussion and
  conclusions" is **discussion** (the section is primarily discussion); a heading that only says
  "Conclusion(s)" / "Concluding remarks" is **conclusion**.
- "Data and code availability" (combined statements) counts as **data_availability**; the LLM
  artifact pass reads both availability kinds, so nothing is lost.
- "Reproducibility", "Acknowledgements", "References", "Appendix", figure-only headings and
  model names ("3 BERT") fall through to **other**.

Matching is case-insensitive and robust to numbering prefixes, ampersands, colons and extra
whitespace.

**Fragment heads.** Real GROBID output promotes sentence fragments and figure/table captions to
``<head>`` (e.g. Cell: ``for gating strategy).``; Nature Comms: ``M``; every paper: ``Figure 1 .``
/ ``FIGURE 1: ...`` / ``Table 2 :``). :func:`is_fragment_head` flags those so the TEI parser can
fold the div into the previous section instead of creating a bogus one: a head is a fragment when
GROBID gave it no number and it is empty/one character, starts lowercase, ends with a closing
bracket plus punctuation, is only numbers/punctuation, or looks like a figure/table caption.
"""

import re

from paperz.contracts.domain import SectionKind

__all__ = ["classify_heading", "is_fragment_head", "parse_number", "strip_number"]

# A leading section number in the heading text when GROBID did not put it in <head n="...">:
# "2.1 Methods", "3. Methods", "A. Introduction", "IV. Results", "A.2 Pre-training Procedure".
_NUMBER_PREFIX_RE = re.compile(r"^\s*(\d+(?:\.\d+)*|[A-Z](?:\.\d+)*|[IVXLC]+)\s*[.:)]?\s+")

# A figure/table caption promoted to a head: "Figure 1 .", "FIGURE 1: ...", "ScaledFigure 2 :",
# "Figure S1 (", "Table 2 :", "Figure 1 |" (on the normalized text; up to 12 leading letters allow
# mangled forms like "scaledfigure").
_CAPTION_HEAD_RE = re.compile(r"^[a-z]{0,12}(?:figure|fig|table)\s*[0-9s]")
# A head that is only numbers and punctuation: "2 .", "(".
_NUMBER_ONLY_RE = re.compile(r"^[\d\s.:|()\[\]-]+$")
# A head ending with a closing bracket plus sentence punctuation: "for gating strategy).".
_CLOSED_SENTENCE_RE = re.compile(r"[)\]]\s*[.,;:!?]$")


def _normalize(heading: str) -> str:
    """Lowercase, '&' -> 'and', every non-alphanumeric run -> one space, stripped."""
    text = heading.lower().replace("&", " and ")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def parse_number(heading: str) -> str | None:
    """The section number written in the heading text ("2.1 Methods" -> "2.1"), or ``None``."""
    match = _NUMBER_PREFIX_RE.match(heading)
    return match.group(1) if match else None


def strip_number(heading: str) -> str:
    """The heading text without its leading number ("2.1 Methods" -> "Methods")."""
    return _NUMBER_PREFIX_RE.sub("", heading, count=1).strip()


def is_fragment_head(heading: str, number: str | None = None) -> bool:
    """Whether a ``<head>`` is not a real section heading but a sentence fragment or a
    figure/table caption GROBID promoted to a head (real output: ``for gating strategy).``,
    ``M``, ``Figure 1 .``, ``FIGURE 1: ...``, ``Table 2 :``).

    A head with a number (``n`` attribute or leading numbering) is always considered real, and
    so is any head that :func:`classify_heading` maps to a known kind (methods, results, data or
    code availability, ...) — folding must never swallow a real section, even a lowercase one
    like the STAR Methods ``scRNA-seq data analysis`` in the Cell fixture.
    """
    if number is not None:
        return False
    if classify_heading(heading) != SectionKind.OTHER:
        return False  # a meaningful heading: never a fragment
    raw = heading.strip()
    if not raw or len(raw) <= 2:
        return True  # "M", "("
    if raw[0].islower():
        return True  # "for gating strategy)." (classifies as other)
    if _CLOSED_SENTENCE_RE.search(raw):
        return True  # ends with ")." / "]."
    if _NUMBER_ONLY_RE.fullmatch(raw):
        return True  # "2 ."
    # figure/table captions ("Figure 1 .", "FIGURE 1: ...", "ScaledFigure 2 :")
    return _CAPTION_HEAD_RE.match(_normalize(raw)) is not None


def classify_heading(heading: str | None) -> SectionKind:
    """Map a section heading to its kind. ``None`` (a ``<div>`` without ``<head>``) -> ``other``."""
    if not heading:
        return SectionKind.OTHER
    text = _normalize(strip_number(heading))
    if not text:
        return SectionKind.OTHER

    def has(pattern: str) -> bool:
        return re.search(pattern, text) is not None

    if has(r"\babstract\b"):
        return SectionKind.ABSTRACT
    if has(
        r"data\s+availability"
        r"|availability\s+of\s+(the\s+|supporting\s+)*(data|materials)"
        r"|data\s+and\s+code\s+availability"
        r"|data\s+accessib\w*"
        r"|data\s+sharing"
        r"|sharing\s+of\s+data"
    ):
        return SectionKind.DATA_AVAILABILITY
    if has(
        r"(code|software)\s+availability"
        r"|availability\s+of\s+(the\s+|source\s+)*(code|software)"
        r"|source\s+code"
        r"|open\s+code"
    ):
        return SectionKind.CODE_AVAILABILITY
    if has(r"conclusion|concluding\s+remarks") and not has(r"\bdiscussion\b"):
        return SectionKind.CONCLUSION
    if has(
        r"\bresults?\b"
        r"|\bexperiments?\b"
        r"|\bevaluation\b"
        r"|\bablation\b"
        r"|\bfindings?\b"
        r"|\bperformance\b"
        r"|\bbenchmarks?\b"
        r"|\bempirical\b"
        r"|case\s+stud"
    ):
        return SectionKind.RESULTS
    if has(r"\bdiscussion\b"):
        return SectionKind.DISCUSSION
    if has(
        r"\bmethods?\b"
        r"|\bmethodology\b"
        r"|materials?\s+and\s+methods?"
        r"|\bexperimental\b"
        r"|\bstudy\s+design\b"
        r"|\bprocedures?\b"
        r"|\bprotocols?\b"
        r"|\bapproach(es)?\b"
        r"|\bmodels?\b"
        r"|\btraining\b"
        r"|pre\s+training"
        r"|fine\s+tuning"
        r"|\bsetup\b"
        r"|\barchitecture\b"
        r"|\bimplementation\b"
        r"|\bdata\s+collection\b"
        r"|\bdatasets?\b"
        r"|\bsubjects?\b"
        r"|\bparticipants?\b"
        r"|\bmaterials?\b"
        r"|statistical\s+analysis"
        r"|\banalysis\b"
    ):
        return SectionKind.METHODS
    if has(
        r"\bintroduction\b"
        r"|\bintro\b"
        r"|related\s+work"
        r"|\bbackground\b"
        r"|prior\s+work"
        r"|previous\s+work"
        r"|literature(\s+review)?"
        r"|\boverview\b"
        r"|\bpreliminaries\b"
        r"|\bmotivation\b"
    ):
        return SectionKind.INTRO
    return SectionKind.OTHER
