"""TEI (GROBID 0.9.x full-text output) -> :class:`~paperz.contracts.parsing.ParsedDocument`.

:func:`parse_tei` is a pure function: string in, ``ParsedDocument`` out, no I/O. It understands the
shape GROBID produces with ``segmentSentences=1`` and ``teiCoordinates=[s, ref, head]`` (see
``paperz.parsing.client``):

- ``teiHeader``: document title (``titleStmt/title[@type="main"]``), the abstract
  (``profileDesc/abstract``, sentence-segmented with coords) and the GROBID version
  (``appInfo/application[@version]``).
- ``text`` (front/body/back): ``<div>`` sections, flattened in document order. A ``<div>``'s text
  is the sentences of the ``<s>`` elements whose *nearest* ``div`` ancestor is that div (falling
  back to its own ``<p>`` texts when segmentation is off), so nested subsections are not
  duplicated into their parent. Divs containing a ``listBibl`` (the reference list) are not
  sections. Pages come from ``coords="page,x,y,w,h;..."`` of the head and the section's own
  sentences/refs (``page_from`` = min, ``page_to`` = max). Heads that are not real headings —
  sentence fragments ("for gating strategy).") and figure/table captions ("Figure 1 .",
  "FIGURE 1: ..."), see :func:`paperz.parsing.sections.is_fragment_head` — are folded into the
  previous section instead of creating a bogus one.
- ``back/listBibl/biblStruct``: the references. ``xml:id`` is the key ("b12"); when GROBID omits
  it, ``b<index>`` is synthesized. DOI/arXiv/PMID come from ``idno`` (normalized like
  :mod:`paperz.pipeline.identifiers`: DOI lowercased without resolver prefix, arXiv without
  "arXiv:"/version/category suffix); a CoRR-style ``idno`` without type is read as arXiv. The
  reference's URL is the first http(s) URL of the ``biblStruct`` — the ``target`` of a
  ``<ptr>`` or ``<ref type="url">``, or an ``<idno type="URL">`` — in document order
  (:func:`_reference_url`). Volume and pages come from the ``biblScope`` elements
  (:func:`_bibl_scopes`): ``unit="volume"``'s text, and ``unit="page"``'s ``from``/``to``
  attributes (else the text split on a dash) — kept as written, so ``"e1001"`` or ``"S12"``
  stay text. **Table fragments**: GROBID sometimes turns a table row into a
  ``biblStruct`` (no title, no authors, no year, no ids, mostly numbers and short tokens, e.g.
  "0.82 0.79 91.2"); those are dropped here (:func:`_is_table_fragment`,
  :func:`looks_like_table_row`) — a reference with any identity (title/authors/year/id/URL) is
  never dropped.
- In-text citations: every ``<ref type="bibr">`` in the document (the abstract included, the
  reference list excluded) becomes one :class:`CitationMention` per target reference. The
  sentence is the enclosing ``<s>`` (or ``<p>`` when GROBID did not segment), the section is the
  nearest ancestor ``<div>``, the page is the first page of the ref's own coords, falling back to
  the sentence's.
- Figures and tables: every ``<figure>`` (``<figure type="table">`` for tables) becomes one
  :class:`ParsedFigure` in document order — the label from ``<label>``, else the label written
  in the ``<head>`` after Figure/Fig./Table/Supplementary ("Table S1" -> "S1"), the caption the
  ``figDesc`` sentences joined with a space (kept as is when it repeats the head). paperz asks
  GROBID for coordinates on ``s``/``ref``/``head`` only, so a figure has none of its own: the
  page and the bbox come from the caption sentences' ``coords`` (the bbox is the union of the
  caption boxes on that page — the caption's box, not the figure's or the head's). A figure with
  neither a label nor a caption, or whose only content is a bare-digit head, is noise and
  skipped. Duplicates — same kind, caption and page, and one label ``None`` or equal labels —
  collapse into one entry, the labelled one winning.

**Numeric ranges.** ``target="#b3 #b4 #b5"`` (GROBID expanded ``[3-5]`` itself) yields one mention
per key. When GROBID leaves the range unexpanded in the text (``[3-5]``, with hyphen, en dash or
em dash, or ``[3, 4, 5]``), :func:`expand_targets` recovers the individual keys: with a single
target ``#bK`` the candidate mappings (1-based, "displayed [3] is b2", and 0-based) are tried and
the one starting at the anchor key wins (ties: containing it, then all keys existing in the
reference list); with no target at all, a pure numeric range/list is read with the 1-based numeric
convention. Keys that do not exist in the reference list are dropped. Expansion is capped
(:data:`MAX_RANGE_EXPANSION`) so a pathological "[1-999]" cannot blow up the contexts list.
"""

import math
import re
from collections.abc import Iterator
from typing import Any, Literal

from lxml import etree

from paperz.contracts.domain import SectionKind
from paperz.contracts.parsing import (
    CitationMention,
    ParsedDocument,
    ParsedFigure,
    ParsedFigureBBox,
    ParsedReference,
    ParsedSection,
)
from paperz.contracts.sources import Identifier, IdKind
from paperz.parsing.sections import classify_heading, is_fragment_head, parse_number
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier
from paperz.references.identifiers import normalize_arxiv_value, normalize_doi_value

__all__ = [
    "coords_boxes",
    "coords_pages",
    "expand_targets",
    "first_page",
    "looks_like_table_row",
    "parse_tei",
]

XML_ID = "{http://www.w3.org/XML/1998/namespace}id"

# Dash variants GROBID leaves in unexpanded ranges: hyphen, en dash, em dash; fullwidth
# parenthesis/comma variants are accepted as well. Built with chr() so the source stays ASCII
# (ruff's ambiguous-unicode check) and the leading "-" in a class is a literal.
_DASH_ONLY = "-" + chr(0x2013) + chr(0x2014)
_NUM_CHARS = _DASH_ONLY + r"\d\s,;" + chr(0xFF0C)
# "[3-5]", "[3, 4, 5]", fullwidth brackets too — a bracketed numeric range/list in a ref's text.
_BRACKETED_NUMBERS_RE = re.compile(
    r"[\[(" + chr(0xFF08) + r"]\s*(\d[" + _NUM_CHARS + r"]*)\s*[\]" + chr(0xFF09) + r")]"
)
# A bare range as the whole ref text: "3-5".
_BARE_RANGE_RE = re.compile(r"^\s*(\d+)\s*[" + _DASH_ONLY + r"]\s*(\d+)\s*$")
_RANGE_PART_RE = re.compile(r"^(\d+)\s*[" + _DASH_ONLY + r"]\s*(\d+)$")
_SPLIT_RE = re.compile(r"[;," + chr(0xFF0C) + r"]|\s+")
_VERSION_SUFFIX_RE = re.compile(r"[vV]\d+$")
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|info:doi/|doi:\s*)", re.IGNORECASE)
_ARXIV_PREFIX_RE = re.compile(r"^\s*(?:arxiv|corr)\s*[:,]?\s*(?:abs/)?", re.IGNORECASE)
_ARXIV_CATEGORY_RE = re.compile(r"\[[A-Za-z0-9.\-]+\]\s*$")
_ARXIV_ID_RE = re.compile(r"^\d{4}\.\d{4,5}$|^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z]{2})?/\d{7}$")
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
#: The word introducing a figure/table label in a head ("Figure", "Fig.", "Table",
#: "Supplementary").
_HEAD_KEYWORD_RE = re.compile(r"figure|fig\.?|table|supplementary", re.IGNORECASE)
#: The label itself after that word: up to two uppercase prefix letters, digits, an optional
#: lowercase suffix — "S1", "A1", "3", "3a" ("Table S1" -> "S1", "Figure A1" -> "A1").
_HEAD_LABEL_RE = re.compile(r"\b([A-Z]{0,2}\d+[a-z]?)\b")

MAX_RANGE_EXPANSION = 50

# --- table fragments (GROBID turns table rows into biblStructs) ------------------------------

#: A "numeric-ish" token: digits with the punctuation tables are full of (decimals, ranges,
#: percentages, comparisons): "0.82", "91.2", "<0.001", "1-3", "p=0.05"? (no — "p=0.05" has a
#: letter, so it counts as a short word token instead).
_TABLEISH_TOKEN_RE = re.compile(r"^[\d.,:;%<>=+\-*/|]+$")
#: An alphabetic token at least this long is a real word ("Nature", "Press"), not a table cell
#: abbreviation ("ns", "SD", "vs").
_REAL_WORD_MIN_CHARS = 4
#: Minimum tokens before a biblStruct's text can be called a table row at all.
_TABLE_ROW_MIN_TOKENS = 3
#: Minimum share of numeric-ish tokens in a table row.
_TABLE_ROW_NUMERIC_SHARE = 0.5


def looks_like_table_row(text: str) -> bool:
    """Whether ``text`` looks like a **table row** rather than reference text: mostly numbers
    and short tokens (e.g. "0.82 0.79 91.2", "1 2.3 ± 0.4 ns <0.001"), with no real word (an
    alphabetic token of :data:`_REAL_WORD_MIN_CHARS`+ characters such as "Nature" or "Press").

    GROBID sometimes emits table rows as ``biblStruct``s; such fragments carry no title, no
    authors, no year and no ids, and are dropped in :func:`parse_tei` (see
    :func:`_is_table_fragment`). Conservative: anything with a real word, or fewer than
    :data:`_TABLE_ROW_MIN_TOKENS` tokens, is not a table row.
    """
    tokens = text.split()
    if len(tokens) < _TABLE_ROW_MIN_TOKENS:
        return False
    numeric = sum(1 for token in tokens if _TABLEISH_TOKEN_RE.match(token))
    if numeric == 0:
        return False
    for token in tokens:
        letters = re.sub(r"[^A-Za-z]", "", token)
        if len(letters) >= _REAL_WORD_MIN_CHARS:
            return False  # a real word: reference text, not a table cell
    return numeric / len(tokens) >= _TABLE_ROW_NUMERIC_SHARE


def _is_table_fragment(bibl: etree._Element, ref: ParsedReference) -> bool:
    """Whether a ``biblStruct`` is a GROBID table fragment (a table row parsed as a reference)
    and must be dropped. A reference with **any** identity — authors, a year, an id (DOI/arXiv/
    PMID), a URL, or a real (non-table-row) title — is never dropped; only titleless, authorless,
    yearless, idless biblStructs whose whole text is a table row are."""
    if ref.authors or ref.year is not None:
        return False
    if ref.doi or ref.arxiv_id or ref.pmid or ref.url:
        return False
    if ref.title is not None and not looks_like_table_row(ref.title):
        return False  # a real title (a numeric "title" is the row itself and falls through)
    return looks_like_table_row(_norm_text(bibl))


def _is_url_ref(element: etree._Element) -> bool:
    return (
        isinstance(element.tag, str)
        and etree.QName(element).localname == "ref"
        and element.get("type") == "url"
        and (element.get("target") or "").startswith(("http://", "https://"))
    )


def _text_parts(element: etree._Element) -> Iterator[str]:
    """Text of ``element`` and its descendants in document order. A ``<ref type="url">`` yields
    its ``target`` instead of its text: GROBID keeps the PDF's line breaks inside the link text
    (``https://github.com/  google-research/bert``), which no URL pattern can match, while the
    target holds the clean URL."""
    if _is_url_ref(element):
        yield f" {element.get('target')} "
    elif element.text:
        yield element.text
    if not _is_url_ref(element):
        for child in element:
            yield from _text_parts(child)
            if child.tail:
                yield child.tail


def _norm_text(element: etree._Element) -> str:
    """All text content of an element, whitespace-collapsed (URL refs replaced by their target)."""
    return " ".join("".join(_text_parts(element)).split())


def coords_pages(coords: str | None) -> list[int]:
    """The page numbers in a ``coords="page,x,y,w,h;page,..."`` attribute (in order)."""
    if not coords:
        return []
    pages: list[int] = []
    for part in coords.split(";"):
        fields = part.split(",")
        if fields and fields[0].strip().isdigit():
            pages.append(int(fields[0]))
    return pages


def first_page(coords: str | None) -> int | None:
    pages = coords_pages(coords)
    return pages[0] if pages else None


def coords_boxes(coords: str | None) -> list[tuple[int, float, float, float, float]]:
    """The ``(page, x, y, w, h)`` boxes of a ``coords="page,x,y,w,h;page,..."`` attribute, in
    order. Parts that are not five numeric fields are skipped, and so are non-finite boxes
    (``nan``/``inf`` parse as floats but would break the jsonb write of ``paper_figures.bbox``)."""
    boxes: list[tuple[int, float, float, float, float]] = []
    if not coords:
        return boxes
    for part in coords.split(";"):
        fields = [field.strip() for field in part.split(",")]
        if len(fields) != 5 or not fields[0].isdigit():
            continue
        try:
            page = int(fields[0])
            x, y, w, h = (float(value) for value in fields[1:])
        except ValueError:
            continue
        if not all(math.isfinite(value) for value in (x, y, w, h)):
            continue
        boxes.append((page, x, y, w, h))
    return boxes


def _numbers_in(text: str) -> list[int]:
    """The citation numbers written in a ref's text: "[3-5]" -> [3, 4, 5], "[3, 4]" -> [3, 4]."""
    numbers: list[int] = []
    for match in _BRACKETED_NUMBERS_RE.finditer(text):
        for part in _SPLIT_RE.split(match.group(1)):
            part = part.strip()
            if not part:
                continue
            range_match = _RANGE_PART_RE.match(part)
            if range_match:
                lo, hi = int(range_match.group(1)), int(range_match.group(2))
                if lo <= hi <= lo + MAX_RANGE_EXPANSION:
                    numbers.extend(range(lo, hi + 1))
                else:
                    numbers.extend((lo, hi))
            elif part.isdigit():
                numbers.append(int(part))
    bare = _BARE_RANGE_RE.match(text)
    if bare:
        lo, hi = int(bare.group(1)), int(bare.group(2))
        if lo <= hi <= lo + MAX_RANGE_EXPANSION:
            numbers.extend(range(lo, hi + 1))
        else:
            numbers.extend((lo, hi))
    return numbers


def expand_targets(target: str | None, text: str, known_keys: set[str]) -> list[str]:
    """The reference keys a ``<ref type="bibr">`` points to, expanding numeric ranges in ``text``.

    ``target`` is GROBID's ``target`` attribute ("#b3 #b4 #b5"); ``text`` is the ref's own text
    ("[3-5]"). Keys not in ``known_keys`` are dropped. Order is preserved, duplicates removed.
    """
    keys: list[str] = []
    for token in re.split(r"[\s;]+", target or ""):
        token = token.strip().lstrip("#")
        if token and token not in keys:
            keys.append(token)

    numbers = _numbers_in(text)
    if len(numbers) >= 2 and len(keys) <= 1:
        # GROBID left the range unexpanded in the text.
        if len(keys) == 1:
            # Anchor #bK: try the 1-based numeric convention ("[3]" is b2) and the 0-based one;
            # the mapping starting at the anchor wins, then one containing it, then one whose
            # keys all exist.
            candidates = [[f"b{n - 1}" for n in numbers], [f"b{n}" for n in numbers]]

            def score(candidate: list[str]) -> tuple[bool, bool, bool]:
                return (
                    keys[0] == candidate[0],
                    keys[0] in candidate,
                    all(k in known_keys for k in candidate),
                )

            expanded = max(candidates, key=score)
            return [k for k in expanded if k in known_keys] or keys
        # No target and a pure numeric range: numeric citation style, "[3]" is b2.
        expanded = [f"b{n - 1}" for n in numbers]
        return [k for k in expanded if k in known_keys]
    return [k for k in keys if k in known_keys]


class _Tei:
    """Element accessor on a namespace-stripped tree: :func:`parse_tei` rewrites every tag to
    its local name, so default-namespace, prefixed (``<tei:TEI>``) and namespace-less TEI all
    work, and ``tag(name)`` is just ``name``."""

    def __init__(self, root: etree._Element) -> None:
        self.root = root

    def tag(self, name: str) -> str:
        return name

    def iter(self, name: str) -> Iterator[etree._Element]:
        return self.root.iter(name)

    def find(self, path: str) -> etree._Element | None:
        return self.root.find(self._path(path))

    def _path(self, path: str) -> str:
        return "/".join(path.split("/"))


def _nearest_ancestor(element: etree._Element, t: _Tei, name: str) -> etree._Element | None:
    current: etree._Element | None = element.getparent()
    tag = t.tag(name)
    while current is not None:
        if current.tag == tag:
            return current
        current = current.getparent()
    return None


def _section_of(
    element: etree._Element,
    div_section: dict[int, tuple[int, SectionKind]],
    text_fallback: tuple[int, SectionKind] | None,
) -> tuple[int, SectionKind] | None:
    """The section an element belongs to, walking ancestors: the abstract element maps to the
    abstract section (ordinal 0, with or without an inner ``<div>``), a registered section div
    maps to its section (refs inside folded or skipped wrapper divs land on the enclosing
    section), and anything else under ``text`` (e.g. body-level footnote ``<note>`` elements,
    which GROBID emits without a wrapping div) falls back to the last section."""
    current: etree._Element | None = element.getparent()
    while current is not None:
        if current.tag == "abstract":
            return (0, SectionKind.ABSTRACT)
        if current.tag == "div" and id(current) in div_section:
            return div_section[id(current)]
        if current.tag == "text" and text_fallback is not None:
            return text_fallback
        current = current.getparent()
    return None


def _own_pages(t: _Tei, div: etree._Element) -> list[int]:
    """Pages of the head and of the s/ref elements whose nearest div ancestor is ``div``."""
    pages: list[int] = []
    head = div.find(t.tag("head"))
    if head is not None:
        pages.extend(coords_pages(head.get("coords")))
    for name in ("s", "ref"):
        for el in div.iter(t.tag(name)):
            if _nearest_ancestor(el, t, "div") is div:
                pages.extend(coords_pages(el.get("coords")))
    return pages


def _own_sentences(t: _Tei, div: etree._Element) -> list[str]:
    """Sentence texts of the ``<s>`` elements whose nearest div ancestor is ``div``; if the div
    has no sentences (segmentation off), its own ``<p>`` texts."""
    sentences = [
        text
        for s in div.iter(t.tag("s"))
        if _nearest_ancestor(s, t, "div") is div and (text := _norm_text(s))
    ]
    if sentences:
        return sentences
    return [
        text
        for p in div.iter(t.tag("p"))
        if _nearest_ancestor(p, t, "div") is div and (text := _norm_text(p))
    ]


def _parse_pers_name(t: _Tei, pers_name: etree._Element | None) -> str | None:
    if pers_name is None:
        return None
    forenames = [_norm_text(f) for f in pers_name.findall(t.tag("forename"))]
    surname = pers_name.find(t.tag("surname"))
    surname_text = _norm_text(surname) if surname is not None else ""
    name = " ".join([*forenames, surname_text]).strip()
    return name or (_norm_text(pers_name) or None)


def _normalize_doi(value: str) -> str | None:
    """Canonical DOI normalization — identical to
    :func:`paperz.pipeline.identifiers.parse_identifier` (percent-decoded, lowercased,
    bioRxiv/medRxiv ``10.1101/`` version suffix stripped), so GROBID references match
    S2/Crossref by DOI and the forms agree.

    An invalid DOI (the value must match ``^10\\.\\d{4,9}/\\S+$`` after normalization — e.g.
    a table number read as a DOI, ``<0.0010.01028/35/7``) is **dropped** (``None``): invalid
    identifiers never become a reference's identifier, and no stub paper is ever created from
    one (:func:`paperz.references.identifiers.normalize_doi_value`)."""
    return normalize_doi_value(value)


def _normalize_arxiv(value: str) -> str | None:
    """Canonical arXiv normalization (``pipeline.identifiers``), after stripping the label
    prefixes GROBID writes ("arXiv:", "CoRR, abs/…", version suffix, category suffix).

    An invalid arXiv id (new or old format) is dropped (``None``) like an invalid DOI."""
    return normalize_arxiv_value(value)


def _try_parse_identifier(value: str) -> Identifier | None:
    try:
        parsed = parse_identifier(value)
    except InvalidIdentifier:
        return None
    return parsed if isinstance(parsed, Identifier) else None


def _reference_url(bibl: etree._Element) -> str | None:
    """The first http(s) URL carried by the ``biblStruct``, in document order: the ``target`` of
    a ``<ptr>`` or a ``<ref type="url">`` (falling back to the ref's text), or the text of an
    ``<idno>`` whose type mentions URL. Non-http(s) targets (``mailto:``, internal refs) are
    ignored — the URL an unresolved reference can be linked to."""
    for element in bibl.iter():
        if not isinstance(element.tag, str):
            continue
        if element.tag == "ptr":
            target = (element.get("target") or "").strip()
            if target.startswith(("http://", "https://")):
                return target
        elif element.tag == "idno" and "url" in (element.get("type") or "").lower():
            value = (element.text or "").strip()
            if value.startswith(("http://", "https://")):
                return value
        elif element.tag == "ref" and element.get("type") == "url":
            target = (element.get("target") or "").strip() or (element.text or "").strip()
            if target.startswith(("http://", "https://")):
                return target
    return None


#: Dash variants a page range's text can use: hyphen, en dash, em dash (built with chr() so the
#: source stays ASCII, like ``_DASH_ONLY`` above).
_PAGE_RANGE_SPLIT_RE = re.compile("[" + _DASH_ONLY + "]")


def _bibl_scopes(bibl: etree._Element) -> tuple[str | None, str | None, str | None]:
    """``(volume, first_page, last_page)`` of a ``biblStruct``, read from its ``biblScope``
    elements: ``unit="volume"``'s text (kept as written — ``"e1001"`` and ``"S12"`` stay text),
    and ``unit="page"``'s ``from``/``to`` attributes, else the scope's text split on a dash
    (hyphen, en or em dash — the first and last numbers of the range)."""
    volume: str | None = None
    first_page: str | None = None
    last_page: str | None = None
    for scope in bibl.iter("biblScope"):
        unit = (scope.get("unit") or "").lower()
        text = " ".join(
            "".join(t.decode() if isinstance(t, bytes) else t for t in scope.itertext()).split()
        )
        if unit in ("volume", "vol"):
            if text:
                volume = text
        elif unit in ("page", "pages", "pp"):
            # from/to attributes win; else the text split on a dash (hyphen, en or em dash) —
            # the parts are kept as written, so "S12" or "e1001" stay text.
            parts = [part.strip(" .,;:") for part in _PAGE_RANGE_SPLIT_RE.split(text)]
            parts = [part for part in parts if part]
            if scope.get("from"):
                first_page = scope.get("from")
            elif parts:
                first_page = parts[0]
            if scope.get("to"):
                last_page = scope.get("to")
            elif parts:
                last_page = parts[-1]
    return volume, first_page, last_page


def _parse_reference(t: _Tei, bibl: etree._Element, index: int) -> ParsedReference:
    key = bibl.get(XML_ID) or f"b{index}"
    analytic = bibl.find(t.tag("analytic"))
    monogr = bibl.find(t.tag("monogr"))

    title: str | None = None
    if analytic is not None:
        title_el = analytic.find(t.tag("title"))
        title = _norm_text(title_el) if title_el is not None else None
    monogr_title: str | None = None
    if monogr is not None:
        monogr_title_el = monogr.find(t.tag("title"))
        monogr_title = _norm_text(monogr_title_el) if monogr_title_el is not None else None
    if title is None:
        title = monogr_title

    venue: str | None = None
    if monogr is not None:
        if analytic is not None:
            venue = monogr_title  # journal / proceedings the analytic part is in
        else:
            meeting = monogr.find(t.tag("meeting"))
            imprint = monogr.find(t.tag("imprint"))
            publisher = imprint.find(t.tag("publisher")) if imprint is not None else None
            venue = (
                (_norm_text(meeting) if meeting is not None else None)
                or (_norm_text(publisher) if publisher is not None else None)
                or monogr_title
            )

    authors: list[str] = []
    container = analytic if analytic is not None else monogr
    if container is not None:
        for tag_name in ("author", "editor"):
            for holder in container.findall(t.tag(tag_name)):
                name = _parse_pers_name(t, holder.find(t.tag("persName")))
                if name:
                    authors.append(name)
            if authors:
                break

    year: int | None = None
    for date in bibl.iter(t.tag("date")):
        match = _YEAR_RE.search(date.get("when") or (date.text or ""))
        if match:
            year = int(match.group(0))
            break

    doi: str | None = None
    arxiv_id: str | None = None
    pmid: str | None = None
    for idno in bibl.iter(t.tag("idno")):
        id_type = (idno.get("type") or "").lower()
        value = (idno.text or "").strip()
        if not value:
            continue
        if "doi" in id_type:
            doi = doi or _normalize_doi(value)
        elif "arxiv" in id_type or "corr" in id_type:
            arxiv_id = arxiv_id or _normalize_arxiv(value)
        elif "pmid" in id_type:
            pmid = pmid or value
        else:
            # Untyped idno (GROBID emits e.g. "10.1038/s41586-020-2797-9" or a CoRR id).
            parsed = _try_parse_identifier(value)
            if parsed is not None and parsed.kind == IdKind.DOI:
                doi = doi or parsed.value
            elif parsed is not None and parsed.kind == IdKind.ARXIV:
                arxiv_id = arxiv_id or parsed.value
            else:
                candidate = _normalize_arxiv(value)
                if candidate:
                    arxiv_id = arxiv_id or candidate

    raw: str | None = None
    for note in bibl.iter(t.tag("note")):
        if "raw" in (note.get("type") or "").lower():
            raw = _norm_text(note)
            break

    volume, first_page, last_page = _bibl_scopes(bibl)

    return ParsedReference(
        key=key,
        raw=raw,
        title=title,
        authors=authors,
        year=year,
        venue=venue,
        volume=volume,
        first_page=first_page,
        last_page=last_page,
        doi=doi,
        arxiv_id=arxiv_id,
        pmid=pmid,
        url=_reference_url(bibl),
    )


def _head_label(head_text: str) -> str | None:
    """The label written in a figure/table head, when the figure carries no ``<label>``: the
    text after the word Figure/Fig./Table/Supplementary, matched as up to two uppercase prefix
    letters + digits + an optional lowercase suffix — "Table S1" -> "S1", "Figure A1" -> "A1",
    "Supplementary Figure 3" -> "3". A head without the word is searched whole ("2 ." -> "2")."""
    keyword = _HEAD_KEYWORD_RE.search(head_text)
    rest = head_text[keyword.end() :] if keyword is not None else head_text
    match = _HEAD_LABEL_RE.search(rest)
    return match.group(1) if match else None


def _parse_figure(t: _Tei, figure: etree._Element) -> ParsedFigure | None:
    """One ``<figure>`` (``<figure type="table">`` for a table) as a :class:`ParsedFigure`, or
    ``None`` when it is noise.

    Noise: neither a label nor a caption (e.g. ``<figure><head>[</head></figure>``), or no
    caption and a head that is only a bare digit (``<head>2</head>`` — the number alone carries
    no caption). A figure with a label but no caption is kept.

    The caption is the figDesc's sentences joined with a space (like section texts), or its
    ``<p>`` texts when segmentation is off; it is kept as is when it repeats the head. The page
    and the bbox come from the caption sentences' coords only (a figure has no coords of its
    own, and the head's coords are not the caption's): the page is the first page of those
    coords, the bbox the union of the caption boxes on that page. When the caption carries no
    coords, both are ``None``.
    """
    head = figure.find(t.tag("head"))
    head_text = _norm_text(head) if head is not None else ""
    label_el = figure.find(t.tag("label"))
    label: str | None = _norm_text(label_el) if label_el is not None else ""
    if not label:
        label = _head_label(head_text)

    fig_desc = figure.find(t.tag("figDesc"))
    caption_elements = list(fig_desc.iter(t.tag("s"))) if fig_desc is not None else []
    if not caption_elements and fig_desc is not None:
        caption_elements = list(fig_desc.iter(t.tag("p")))  # segmentation off
    if caption_elements:
        caption = " ".join(text for el in caption_elements if (text := _norm_text(el))) or None
    else:
        caption = _norm_text(fig_desc) if fig_desc is not None else ""
        caption = caption or None

    if label is None and caption is None:
        return None  # noise: no label, no caption
    if caption is None and head_text.isdigit():
        return None  # noise: the head is a bare digit and there is no caption

    kind: Literal["figure", "table"] = (
        "table" if (figure.get("type") or "") == "table" else "figure"
    )

    boxes = [box for el in caption_elements for box in coords_boxes(el.get("coords"))]
    page = boxes[0][0] if boxes else None
    bbox: ParsedFigureBBox | None = None
    if page is not None:
        on_page = [box for box in boxes if box[0] == page]
        if on_page:
            x0 = min(box[1] for box in on_page)
            y0 = min(box[2] for box in on_page)
            x1 = max(box[1] + box[3] for box in on_page)
            y1 = max(box[2] + box[4] for box in on_page)
            bbox = ParsedFigureBBox(page=page, x=x0, y=y0, w=x1 - x0, h=y1 - y0)

    return ParsedFigure(
        ordinal=0,  # assigned by the caller, in document order
        kind=kind,
        label=label,
        caption=caption,
        page=page,
        bbox=bbox,
    )


def parse_tei(tei: str) -> ParsedDocument:
    """Parse GROBID TEI XML into a :class:`ParsedDocument`.

    Raises :class:`ValueError` when the input is not well-formed XML (the parse step treats that
    as a permanent failure of the file).
    """
    try:
        root = etree.fromstring(tei.encode("utf-8"))
    except etree.XMLSyntaxError as exc:
        raise ValueError(f"invalid TEI XML: {exc}") from exc
    if not isinstance(root.tag, str) or etree.QName(root).localname != "TEI":
        local = etree.QName(root).localname if isinstance(root.tag, str) else str(root.tag)
        raise ValueError(f"not a TEI document: root element is <{local}>")
    # Strip namespaces so default-namespace, prefixed (<tei:TEI>) and namespace-less TEI all
    # parse identically; attributes like xml:id keep their namespace and are read via XML_ID.
    for element in root.iter():
        if isinstance(element.tag, str):
            element.tag = etree.QName(element).localname
    t = _Tei(root)

    # The document title comes from the header's titleStmt only — biblStruct analytic titles
    # also carry type="main" and must not be picked up.
    title: str | None = None
    title_stmt = t.find("teiHeader/fileDesc/titleStmt")
    if title_stmt is not None:
        for title_el in title_stmt.findall(t.tag("title")):
            if title_el.get("type") == "main":
                title = _norm_text(title_el)
                break
        if title is None:
            first = title_stmt.find(t.tag("title"))
            title = _norm_text(first) if first is not None else None

    grobid_version: str | None = None
    for application in t.iter("application"):
        if application.get("ident") == "GROBID":
            grobid_version = application.get("version")
            break

    references: list[ParsedReference] = []
    bibl_index = 0
    for list_bibl in t.iter("listBibl"):
        for bibl in list_bibl.iter(t.tag("biblStruct")):
            # The synthesized key index counts every biblStruct (dropped fragments included),
            # so the keys of the kept references are stable across a drop.
            parsed_ref = _parse_reference(t, bibl, bibl_index)
            bibl_index += 1
            if _is_table_fragment(bibl, parsed_ref):
                continue  # a table row GROBID turned into a biblStruct: not a reference
            references.append(parsed_ref)
    known_keys = {ref.key for ref in references}

    # --- sections: the abstract first (ordinal 0), then every div under text/ in doc order ---
    # Sections are accumulated as mutable builds (fragment heads fold into the previous one) and
    # frozen into ParsedSection at the end.
    builds: list[dict[str, Any]] = []
    div_section: dict[int, tuple[int, SectionKind]] = {}
    # lxml hands out a fresh Python proxy per access unless one is alive; keeping the registered
    # divs referenced makes id() a stable key for the mention scan below.
    keepalive: list[etree._Element] = []

    abstract_text = ""
    abstract_pages: list[int] = []
    abstract_el = t.find("teiHeader/profileDesc/abstract")
    if abstract_el is not None:
        parts: list[str] = []
        for s in abstract_el.iter(t.tag("s")):
            text = _norm_text(s)
            if text:
                parts.append(text)
                abstract_pages.extend(coords_pages(s.get("coords")))
        if not parts:
            for p in abstract_el.iter(t.tag("p")):
                text = _norm_text(p)
                if text:
                    parts.append(text)
                    abstract_pages.extend(coords_pages(p.get("coords")))
        abstract_text = " ".join(parts)
        # Citations in the abstract belong to the abstract section.
        for div in abstract_el.iter(t.tag("div")):
            div_section[id(div)] = (0, SectionKind.ABSTRACT)
            keepalive.append(div)
    if abstract_text:
        builds.append(
            {
                "ordinal": 0,
                "kind": SectionKind.ABSTRACT,
                "heading": None,
                "number": None,
                "sentences": parts,
                "pages": abstract_pages,
            }
        )
    text_el = t.find("text")
    text_fallback: tuple[int, SectionKind] | None = None
    if text_el is not None:
        for div in text_el.iter(t.tag("div")):
            if any(True for _ in div.iter(t.tag("listBibl"))):
                continue  # the reference list is not a body section
            head = div.find(t.tag("head"))
            heading = _norm_text(head) if head is not None else None
            number = (head.get("n") if head is not None else None) or (
                parse_number(heading) if heading else None
            )
            sentences = _own_sentences(t, div)
            if not sentences and heading is None:
                continue  # an empty wrapper div
            pages = _own_pages(t, div)
            if (
                heading is not None
                and builds
                and builds[-1]["kind"] is not SectionKind.ABSTRACT
                and is_fragment_head(heading, number)
            ):
                # A sentence fragment or figure/table caption promoted to a head: fold the div
                # into the previous section instead of creating a bogus one. Never into the
                # abstract: a leading fragment div usually carries real body text (e.g. the
                # first paragraph of a Nature Comms paper under a stray "M" head).
                target = builds[-1]
                target["sentences"].extend(sentences)
                target["pages"].extend(pages)
                div_section[id(div)] = (target["ordinal"], target["kind"])
                keepalive.append(div)
                continue
            ordinal = len(builds)
            kind = classify_heading(heading)
            builds.append(
                {
                    "ordinal": ordinal,
                    "kind": kind,
                    "heading": heading or None,
                    "number": number,
                    "sentences": sentences,
                    "pages": pages,
                }
            )
            div_section[id(div)] = (ordinal, kind)
            keepalive.append(div)

        # Loose sentences GROBID emits without a wrapping <div> — footnotes as <note> directly
        # under <body>/<back> — must not be dropped: append them to the last section.
        loose = [
            text
            for s in text_el.iter(t.tag("s"))
            if _nearest_ancestor(s, t, "div") is None
            and _nearest_ancestor(s, t, "listBibl") is None
            and (text := _norm_text(s))
        ]
        if not loose:
            loose = [
                text
                for p in text_el.iter(t.tag("p"))
                if _nearest_ancestor(p, t, "div") is None
                and _nearest_ancestor(p, t, "listBibl") is None
                and (text := _norm_text(p))
            ]
        if loose:
            loose_pages = [
                page
                for el in text_el.iter(t.tag("s"))
                if _nearest_ancestor(el, t, "div") is None
                and _nearest_ancestor(el, t, "listBibl") is None
                for page in coords_pages(el.get("coords"))
            ]
            if builds:
                target = builds[-1]
                target["sentences"].extend(loose)
                target["pages"].extend(loose_pages)
            else:
                builds.append(
                    {
                        "ordinal": 0,
                        "kind": SectionKind.OTHER,
                        "heading": None,
                        "number": None,
                        "sentences": loose,
                        "pages": loose_pages,
                    }
                )
        # Refs outside any div (body-level notes) map to the last section.
        text_fallback = (builds[-1]["ordinal"], builds[-1]["kind"]) if builds else None
        keepalive.append(text_el)

    sections = [
        ParsedSection(
            ordinal=build["ordinal"],
            kind=build["kind"],
            heading=build["heading"],
            number=build["number"],
            text=" ".join(build["sentences"]),
            page_from=min(build["pages"]) if build["pages"] else None,
            page_to=max(build["pages"]) if build["pages"] else None,
        )
        for build in builds
    ]

    # --- mentions: every <ref type="bibr"> in the document except inside the reference list ---
    mentions: list[CitationMention] = []
    for ref in t.iter("ref"):
        if ref.get("type") != "bibr":
            continue
        if _nearest_ancestor(ref, t, "listBibl") is not None:
            continue
        ref_text = _norm_text(ref)
        sentence_el = _nearest_ancestor(ref, t, "s")
        if sentence_el is None:
            sentence_el = _nearest_ancestor(ref, t, "p")
        sentence = _norm_text(sentence_el) if sentence_el is not None else ref_text
        page = first_page(ref.get("coords"))
        if page is None and sentence_el is not None:
            page = first_page(sentence_el.get("coords"))
        section = _section_of(ref, div_section, text_fallback)
        section_ordinal: int | None = None
        section_kind = SectionKind.OTHER
        if section is not None:
            section_ordinal, section_kind = section
        for key in expand_targets(ref.get("target"), ref_text, known_keys):
            mentions.append(
                CitationMention(
                    reference_key=key,
                    sentence=sentence,
                    section_ordinal=section_ordinal,
                    section_kind=section_kind,
                    page=page,
                )
            )

    # --- figures and tables: every <figure> in the document, in document order ---------------
    # GROBID emits duplicates (the same caption and coords twice, the second without a label).
    # Two kept items are duplicates when their (kind, caption, page) match AND one label is None
    # or the labels are equal — so "Figure 3 (continued)" and "Figure 4 (continued)" on one page
    # are both kept (different labels), a figure and a table with the same caption are both kept
    # (different kinds), and a later Figure 9 with the caption/page of an earlier Figure 1 is
    # kept. Among duplicates the labelled one wins.
    figures: list[ParsedFigure] = []
    seen: dict[tuple[str, str, int | None], list[int]] = {}  # (kind, caption, page) -> indexes
    for figure in t.iter("figure"):
        parsed = _parse_figure(t, figure)
        if parsed is None:
            continue
        if parsed.caption is not None:
            dup_key = (parsed.kind, parsed.caption, parsed.page)
            duplicate = next(
                (
                    index
                    for index in seen.get(dup_key, [])
                    if (
                        parsed.label is None
                        or figures[index].label is None
                        or figures[index].label == parsed.label
                    )
                ),
                None,
            )
            if duplicate is not None:
                if parsed.label is not None and figures[duplicate].label is None:
                    # the duplicate carries the label: keep the labelled one, in its place
                    figures[duplicate] = parsed.model_copy(
                        update={"ordinal": figures[duplicate].ordinal}
                    )
                continue
            seen.setdefault(dup_key, []).append(len(figures))
        figures.append(parsed.model_copy(update={"ordinal": len(figures)}))

    return ParsedDocument(
        title=title or None,
        abstract=abstract_text or None,
        sections=sections,
        references=references,
        mentions=mentions,
        figures=figures,
        grobid_version=grobid_version,
    )
