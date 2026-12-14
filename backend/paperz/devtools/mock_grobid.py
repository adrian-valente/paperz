"""Mock GROBID service: serve the recorded TEI fixtures by PDF sha256, with a deterministic
synthetic-TEI fallback in ``--synthetic`` mode.

Mounted by :mod:`paperz.devtools.mock_sources` under the paths the E2E stack points at
(``PAPERZ_GROBID_URL=http://mock:8099/grobid``, so requests arrive as ``/grobid/api/...``; the
bare ``/api/...`` spelling is served too, for a base URL without the ``/grobid`` prefix):

- ``GET /api/isalive`` -> ``200`` plain text ``true`` (what GROBID's healthcheck expects);
- ``GET /api/version`` -> JSON like the real 0.9.x one (``{"version": ..., "revision": ...}``);
- ``POST /api/processFulltextDocument`` (multipart ``input`` file field, plus the usual form
  fields, which are ignored): the uploaded PDF's sha256 is looked up in
  ``tests/fixtures/grobid.manifest.json``; a hit returns that fixture's TEI verbatim
  (``application/xml``). Otherwise, in ``--synthetic`` mode, :func:`synthetic_tei` builds a small
  but non-trivial deterministic TEI document from the shared :func:`synthetic_document` model —
  the same model the mock sources render into the synthetic multi-page PDF for that URL, so the
  TEI's sentences sit on the pages their coords say and match the PDF's text layer (title,
  abstract, introduction/methods/results/discussion/data-availability/code-availability sections,
  a reference list derived from what the mock's synthetic S2 papers cite, and in-text
  ``<ref type="bibr">`` mentions with coordinates) that :func:`paperz.parsing.tei.parse_tei` parses
  into sections, references and citation mentions. Non-PDF input gets ``400`` like GROBID; an
  unknown PDF sha256 outside synthetic mode is a loud miss (404), so a missing fixture is easy to
  spot.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as _xml_escape

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from paperz.contracts.blobstore import sha256_hex

logger = logging.getLogger("paperz.devtools.mock_grobid")

__all__ = [
    "DEFAULT_GROBID_VERSION",
    "DEMO_ARXIV_ID",
    "DEMO_ARXIV_LINK_TITLE",
    "DEMO_ARXIV_URL",
    "DEMO_GITHUB_URL",
    "DEMO_KEY_AUTHORS",
    "DEMO_KEY_FIRST_PAGE",
    "DEMO_KEY_LAST_PAGE",
    "DEMO_KEY_PMID",
    "DEMO_KEY_VENUE",
    "DEMO_KEY_VOLUME",
    "DEMO_KEY_YEAR",
    "DEMO_TITLE_ONLY_TITLE",
    "DEMO_WEB_TITLE",
    "GROBID_API_PATHS",
    "ReferenceSpec",
    "SyntheticDocument",
    "SyntheticLine",
    "TeiEntry",
    "attach_grobid_routes",
    "is_demo_reference_seed",
    "load_tei_index",
    "synth_hash",
    "synth_int",
    "synthetic_document",
    "synthetic_tei",
    "synthetic_title",
    "synthetic_year",
]

DEFAULT_GROBID_VERSION = "0.9.1"

#: The API paths served at both ``/grobid`` and the root (base URL with/without the prefix).
GROBID_API_PATHS = ("isalive", "version", "processFulltextDocument")


@dataclass(frozen=True)
class TeiEntry:
    """A recorded TEI fixture: the TEI XML and the GROBID version that produced it."""

    tei: str
    version: str | None = None


def load_tei_index(fixtures_dir: Path) -> dict[str, TeiEntry]:
    """Map every recorded fixture's ``pdf_sha256`` to its TEI, from ``grobid.manifest.json``
    (``<fixtures_dir>/grobid.manifest.json``, TEI files in ``<fixtures_dir>/grobid/``).

    Returns an empty dict when the manifest or directory does not exist. Both manifest shapes
    are accepted: ``{"fixtures": {<slug>: {...}}}`` (what :mod:`paperz.devtools.record_grobid`
    writes) and a bare ``{<slug>: {...}}``.
    """
    manifest_path = fixtures_dir / "grobid.manifest.json"
    if not manifest_path.is_file():
        return {}
    manifest = json.loads(manifest_path.read_text())
    entries = manifest.get("fixtures") if isinstance(manifest, dict) else None
    if not isinstance(entries, dict):
        entries = manifest if isinstance(manifest, dict) else {}
    tei_dir = fixtures_dir / "grobid"
    index: dict[str, TeiEntry] = {}
    for slug, meta in sorted(entries.items()):
        if not isinstance(meta, dict):
            continue
        sha = meta.get("pdf_sha256")
        file_name = meta.get("file")
        if not isinstance(sha, str) or not isinstance(file_name, str):
            continue
        tei_path = tei_dir / file_name
        if not tei_path.is_file():
            logger.warning("mock grobid: manifest entry %s points at missing %s", slug, tei_path)
            continue
        version = meta.get("grobid_version")
        index[sha.lower()] = TeiEntry(
            tei=tei_path.read_text(), version=str(version) if version else None
        )
    return index


def grobid_version_of(index: dict[str, TeiEntry]) -> str:
    """The version reported by ``GET /api/version``: the fixtures' most common one."""
    versions = [entry.version for entry in index.values() if entry.version]
    if versions:
        return max(set(versions), key=versions.count)
    return DEFAULT_GROBID_VERSION


# --- synthetic hash primitives -------------------------------------------------------------
#
# The deterministic hash helpers shared with :mod:`paperz.devtools.mock_sources` (which imports
# them from here, so the mock TEI and the mock S2 answers derive from one generator): the same
# seed always yields the same synthetic title / year.

SYNTH_TITLE_WORDS = (
    "attention",
    "diffusion",
    "retrieval",
    "graph",
    "bayesian",
    "contrastive",
    "sparse",
    "multimodal",
    "causal",
    "federated",
    "topological",
    "adversarial",
    "self-supervised",
    "neuromorphic",
    "quantum",
    "stochastic",
    "hierarchical",
    "online",
    "robust",
    "scalable",
)


def synth_hash(text: str) -> str:
    """sha256 hex of ``text`` — the seed of every synthetic value."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def synth_int(text: str) -> int:
    """A stable int derived from ``text`` (first 16 hex chars of its sha256)."""
    return int(synth_hash(text)[:16], 16)


def synthetic_title(seed: str) -> str:
    """The deterministic synthetic title of ``seed``."""
    value = synth_int(seed)
    words = SYNTH_TITLE_WORDS
    return (
        f"Synthetic {words[value % len(words)]} study of "
        f"{words[(value >> 7) % len(words)]} and {words[(value >> 14) % len(words)]} "
        f"({synth_hash(seed)[:8]})"
    )


def synthetic_year(seed: str) -> int:
    """The deterministic synthetic year of ``seed`` (2015-2024)."""
    return 2015 + synth_int(seed) % 10


# --- synthetic document (TEI + PDF, one shared model) ------------------------------------
#
# The synthetic PDF and the synthetic TEI must agree, so both derive from one document model,
# :func:`synthetic_document`, keyed on the same seed (a synthetic paper's PDF source URL). The
# PDF renderer (:func:`paperz.devtools.mock_sources.make_synthetic_pdf`) draws every line as one
# Helvetica text line on the page its coords say, and the TEI puts the same text in an ``<s>``
# with the same page/line coords — so chunks' ``page_from``/``page_to`` and the reader's text
# layer match, and a search passage click flashes real text.
#
# Layout: page 1 carries the mock marker line (line 0, kept for the E2E smoke check) and the
# abstract (lines 1-2); pages 2..7 carry the six body sections, each with its head on line 0 and
# its sentences on the following lines. Exactly one line — the data-availability sentence —
# contains a standalone 8-hex token (``short``), so a full-text search for that token hits exactly
# one chunk, and that one-sentence section's chunk text is exactly that PDF line (the semantic
# search check searches it verbatim with ``mode=semantic``).

# The mock-sources generated PDFs embed their source URL in the content stream; extracting it
# lets the synthetic TEI's references come from what that (synthetic) paper actually cites.
_MOCK_PDF_URL_RE = re.compile(rb"paperz mock sources PDF - url: (\S+) - ")

_SYNTHETIC_SECTIONS = (
    ("1", "Introduction"),
    ("2", "Methods"),
    ("3", "Results"),
    ("4", "Discussion"),
    ("5", "Data Availability"),
    ("6", "Code Availability"),
)

#: Body-sentence vocabulary: plain ASCII words, no hex, so the only standalone 8-hex token in a
#: synthetic PDF is the data-availability one.
_SENTENCE_WORDS = (
    "retrieval",
    "diffusion",
    "graph",
    "bayesian",
    "contrastive",
    "sparse",
    "multimodal",
    "causal",
    "federated",
    "topological",
    "adversarial",
    "robust",
    "scalable",
    "stochastic",
    "hierarchical",
)


@dataclass(frozen=True)
class SyntheticLine:
    """One text line of the synthetic document, drawn in the PDF and put in the TEI.

    ``sentence`` is the text without the citation markers and the final period; ``text`` is the
    full line as drawn in the PDF (and the TEI ``<s>``'s normalized text): ``sentence`` + the
    ``[n]`` markers + ``.``.
    """

    line: int
    role: str  # "marker" | "abstract" | "head" | "body"
    sentence: str
    refs: tuple[str, ...] = ()
    text: str = ""


@dataclass(frozen=True)
class SyntheticDocument:
    """The pages of one synthetic paper: ``pages[p - 1]`` is page ``p``'s lines, in order."""

    seed: str
    short: str
    title: str
    year: int
    pages: tuple[tuple[SyntheticLine, ...], ...]


def _line_text(sentence: str, refs: Sequence[str]) -> str:
    """The full line text for ``sentence`` citing ``refs``: ``"... [0] [1]."``."""
    if not refs:
        return f"{sentence}."
    markers = " ".join(f"[{key[1:]}]" for key in refs)
    return f"{sentence} {markers}."


def synthetic_document(seed: str, *, ref_keys: Sequence[str] = ()) -> SyntheticDocument:
    """The deterministic document for ``seed`` (a synthetic PDF's source URL, or a sha256).

    ``ref_keys`` are the bibl keys the TEI's reference list will carry (``b0``, ``b1``, …), so
    the citation markers the PDF draws are the same ones the TEI mentions. Seven pages: the
    marker line + abstract on page 1, one section per page on pages 2..7.
    """
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    short = digest[:8]
    value = int(digest[:16], 16)
    title = f"Synthetic mock paper {short} on deterministic parsing"
    year = 2018 + int(digest[:2], 16) % 7
    keys = list(ref_keys)

    def pick(i: int) -> str:
        return _SENTENCE_WORDS[(value >> (i * 5)) % len(_SENTENCE_WORDS)]

    def body(sentence: str, line: int, refs: Sequence[str] = ()) -> SyntheticLine:
        return SyntheticLine(
            line=line,
            role="body",
            sentence=sentence,
            refs=tuple(refs),
            text=_line_text(sentence, refs),
        )

    # Page 1: the mock marker line (drawn as text so the reader's text layer shows it) and the
    # abstract's two sentences.
    page_one: list[SyntheticLine] = [
        SyntheticLine(
            line=0,
            role="marker",
            sentence=f"paperz mock sources PDF - url: {seed} - synthetic full text",
            text=f"paperz mock sources PDF - url: {seed} - synthetic full text.",
        ),
        SyntheticLine(
            line=1,
            role="abstract",
            sentence=(
                "This synthetic abstract exists only inside the paperz mock sources service and "
                "describes the deterministic mock document"
            ),
            text=(
                "This synthetic abstract exists only inside the paperz mock sources service and "
                "describes the deterministic mock document."
            ),
        ),
        SyntheticLine(
            line=2,
            role="abstract",
            sentence=(
                "It is parsed by the mock GROBID into sections, references and citation mentions "
                "for the end to end stack"
            ),
            text=(
                "It is parsed by the mock GROBID into sections, references and citation mentions "
                "for the end to end stack."
            ),
        ),
    ]
    pages: list[tuple[SyntheticLine, ...]] = [tuple(page_one)]
    for index, (number, heading) in enumerate(_SYNTHETIC_SECTIONS):
        lines: list[SyntheticLine] = [
            SyntheticLine(line=0, role="head", sentence=heading, text=f"{number} {heading}.")
        ]
        if index == 4:
            # Data availability: exactly one TEI sentence, carrying the only standalone hex
            # token (the E2E's full-text query word and the exact semantic query text); the
            # filler line keeps the page at several lines without entering any chunk.
            refs = (keys[-1],) if keys else ()
            lines.append(
                body(
                    f"Data availability for synthetic paper {short} is stated in this single "
                    "mock sentence",
                    1,
                    refs,
                )
            )
            lines.append(
                SyntheticLine(
                    line=2,
                    role="filler",
                    sentence="All statements on this page are synthetic and deterministic",
                    text="All statements on this page are synthetic and deterministic.",
                )
            )
        else:
            first_refs: tuple[str, ...] = (
                (keys[index % len(keys)], keys[(index + 1) % len(keys)])
                if len(keys) >= 2
                else ((keys[0],) if keys else ())
            )
            lines.append(
                body(
                    f"The {heading.lower()} of this synthetic mock paper discusses {pick(index)} "
                    f"and {pick(index + 3)} with deterministic results",
                    1,
                    first_refs,
                )
            )
            lines.append(
                body(
                    f"Further synthetic sentences keep the {heading.lower()} text non-trivial "
                    "for chunking and citation contexts",
                    2,
                    (keys[(2 * index + 1) % len(keys)],) if keys else (),
                )
            )
            lines.append(
                body(
                    f"Every value in the {heading.lower()} is derived from the document seed so "
                    "the mock stays reproducible",
                    3,
                )
            )
            if index == 2 and len(keys) >= 2:
                # A multi-target mention (a citation pair) in the results section.
                lines.append(body("Related work is cited together here", 4, (keys[0], keys[1])))
        pages.append(tuple(lines))
    return SyntheticDocument(seed=seed, short=short, title=title, year=year, pages=tuple(pages))


# --- demo references for the reference-resolution E2E ----------------------------------------
#
# For one seed paper in five (deterministic on the seed, so a fixed DOI always gets them), the
# synthetic bibliography starts with three references that exercise the identifier-first
# resolution: an arXiv link only (the mock S2 batch knows the id), a web reference (a GitHub URL
# and a blog title) and a title-only reference (resolved later by the background title search).

#: The arXiv id of the demo reference, and the URL carrying it.
DEMO_ARXIV_ID = "2401.12345"
DEMO_ARXIV_URL = f"https://arxiv.org/abs/{DEMO_ARXIV_ID}"
#: The demo arXiv reference's written title: exactly what the mock S2 batch answers for
#: ``arXiv:<id>`` (so the id record does not contradict it and links by id).
DEMO_ARXIV_LINK_TITLE = synthetic_title(f"arXiv:{DEMO_ARXIV_ID}")

#: The demo web reference: a GitHub repository URL and an engineering-blog title.
DEMO_GITHUB_URL = "https://github.com/example-org/paperz-mock-refs"
DEMO_WEB_TITLE = "Notes on deterministic mock references (engineering blog)"

#: The demo title-only reference: no link, no id — resolved by the background title search
#: (its year is the mock S2 search/match answer's year for that title, so the match is confident).
DEMO_TITLE_ONLY_TITLE = "A title-only synthetic reference about retrieval evaluation"

#: R3: the demo **title-less journal reference** (volume and pages included), matched by its
#: citation key — the mock sources answer its ECitMatch line with :data:`DEMO_KEY_PMID`, whose
#: esummary record passes the acceptance rule, so the job links it by PMID through the S2 batch.
DEMO_KEY_AUTHORS = ["Grace Hopper", "Alan Turing"]
DEMO_KEY_YEAR = 2019
DEMO_KEY_VENUE = "Journal of Mock Physiology"
DEMO_KEY_VOLUME = "42"
DEMO_KEY_FIRST_PAGE = "101"
DEMO_KEY_LAST_PAGE = "112"
DEMO_KEY_PMID = "88000001"


def is_demo_reference_seed(seed: str) -> bool:
    """Whether the synthetic document for ``seed`` carries the demo references (one seed in
    five, deterministically). The E2E seed paper with them is the OA DOI
    ``10.9999/paperz-r1-demo-1`` (its PDF URL is the seed)."""
    return synth_int(f"refdemo:{seed}") % 5 == 0


#: A reference spec: ``(title, authors, year, doi, venue, url, volume, first_page, last_page)``
#: — ``title`` ``None`` renders an empty analytic title (a title-less reference), and the last
#: three are the ``biblScope`` details.
ReferenceSpec = tuple[
    "str | None",
    list[str],
    "int | None",
    "str | None",
    str,
    "str | None",
    "str | None",
    "str | None",
    "str | None",
]


def _demo_reference_specs() -> list[ReferenceSpec]:
    """The demo references as specs (see :data:`ReferenceSpec`)."""
    search_seed = f"search:{' '.join(DEMO_TITLE_ONLY_TITLE.split()).lower()}"
    return [
        # arXiv link only: linked by the identifier stage (one S2 batch call knows the id).
        (
            DEMO_ARXIV_LINK_TITLE,
            ["Grace Hopper"],
            2024,
            None,
            "arXiv preprint",
            DEMO_ARXIV_URL,
            None,
            None,
            None,
        ),
        # a web reference: never searched, shown as written with its domain and an Open link.
        (
            DEMO_WEB_TITLE,
            ["Mock Author"],
            2025,
            None,
            "GitHub repository",
            DEMO_GITHUB_URL,
            None,
            None,
            None,
        ),
        # title-only: pending at parse, linked by the background job's S2 title search.
        (
            DEMO_TITLE_ONLY_TITLE,
            [],
            synthetic_year(search_seed),
            None,
            "Workshop on Mock Evaluation",
            None,
            None,
            None,
            None,
        ),
        # R3: title-less journal reference with volume and pages: pending at parse, matched by
        # citation key (ECitMatch hit in the mock sources) and linked by PMID.
        (
            None,
            DEMO_KEY_AUTHORS,
            DEMO_KEY_YEAR,
            None,
            DEMO_KEY_VENUE,
            None,
            DEMO_KEY_VOLUME,
            DEMO_KEY_FIRST_PAGE,
            DEMO_KEY_LAST_PAGE,
        ),
    ]


def _pdf_seed(pdf: bytes) -> str:
    """The seed for one uploaded PDF: its embedded mock-sources URL when present (so the
    synthetic references match the synthetic paper's S2 reference list), else its sha256."""
    match = _MOCK_PDF_URL_RE.search(pdf)
    if match is not None:
        return match.group(1).decode("ascii", errors="replace")
    return sha256_hex(pdf)


def _coords(page: int, line: int) -> str:
    return f"{page},72.00,{700 - line * 14:.2f},220.00,9.46"


def _generic_references(seed: str) -> list[dict[str, Any]]:
    """Fallback reference items (S2 ``/references`` shape) when no S2 generator is supplied."""
    items: list[dict[str, Any]] = []
    for i in range(4):
        digest = hashlib.sha256(f"{seed}#mockref{i}".encode()).hexdigest()
        items.append(
            {
                "citedPaper": {
                    "title": f"Synthetic cited work {digest[:8]}",
                    "authors": [{"name": f"Author {digest[:4]}"}],
                    "year": 2016 + int(digest[:2], 16) % 9,
                    "venue": "Journal of Mock Results",
                    "externalIds": {"DOI": f"10.9999/pz-mock-{digest[:12]}"},
                }
            }
        )
    return items


def _reference_fields(item: dict[str, Any]) -> tuple[str, list[str], int | None, str | None, str]:
    raw_paper = item.get("citedPaper")
    paper: dict[str, Any] = raw_paper if isinstance(raw_paper, dict) else {}
    title = str(paper.get("title") or "Untitled synthetic reference")
    authors = [
        str(author.get("name"))
        for author in paper.get("authors") or []
        if isinstance(author, dict) and author.get("name")
    ] or ["Mock Author"]
    year = paper.get("year")
    year = int(year) if isinstance(year, int) else None
    raw_external = paper.get("externalIds")
    external: dict[str, Any] = raw_external if isinstance(raw_external, dict) else {}
    raw_doi = external.get("DOI")
    doi = raw_doi if isinstance(raw_doi, str) else None
    venue = str(paper.get("venue") or "Journal of Mock Results")
    return title, authors, year, doi, venue


def synthetic_tei(
    pdf: bytes,
    *,
    reference_factory: Callable[[str], list[dict[str, Any]]] | None = None,
    grobid_version: str = DEFAULT_GROBID_VERSION,
) -> str:
    """A small, deterministic TEI document for ``pdf`` (unknown to the fixtures).

    ``reference_factory`` maps the PDF's seed to S2-shaped reference items (the mock sources
    pass :func:`paperz.devtools.mock_sources.synthetic_reference_items`, so the bibliography
    matches what the synthetic paper cites in S2); without it, generic references are derived
    from the sha256. The document's text comes from :func:`synthetic_document` for the same seed,
    so it agrees line by line with the synthetic PDF the mock sources serve for that URL: the
    abstract on page 1, six sections (intro/methods/results/discussion/data/code availability)
    on pages 2..7, the reference list, and in-text ``<ref type="bibr">`` mentions with
    coordinates. It parses with :func:`paperz.parsing.tei.parse_tei`.
    """
    seed = _pdf_seed(pdf)
    references = (
        reference_factory(seed) if reference_factory is not None else _generic_references(seed)
    )
    # Reference specs (see ReferenceSpec); the demo references come first for a demo seed (one in
    # five), so their keys are b0..b3.
    specs: list[ReferenceSpec] = (
        list(_demo_reference_specs()) if is_demo_reference_seed(seed) else []
    )
    for item in references[:8]:
        title, authors, year, doi, venue = _reference_fields(item)
        specs.append((title, authors, year, doi, venue, None, None, None, None))
    if not specs:
        title, authors, year, doi, venue = _reference_fields({})
        specs.append((title, authors, year, doi, venue, None, None, None, None))
    refs: list[tuple[str, *ReferenceSpec]] = [(f"b{i}", *spec) for i, spec in enumerate(specs)]
    document = synthetic_document(seed, ref_keys=[ref[0] for ref in refs])

    def sentence_xml(page: int, line: SyntheticLine) -> str:
        # The <s> text normalizes to exactly ``line.text`` (the PDF line): the markers sit in
        # the refs' text, separated by single spaces, with the period as the last tail.
        if line.refs:
            refs_xml = " ".join(
                f'<ref type="bibr" coords="{_coords(page, line.line)}" target="#{key}">'
                f"[{key[1:]}]</ref>"
                for key in line.refs
            )
            body = f"{_xml_escape(line.sentence)} {refs_xml}."
        else:
            body = f"{_xml_escape(line.sentence)}."
        return f'<s coords="{_coords(page, line.line)}">{body}</s>'

    abstract = "".join(
        f"<p>{sentence_xml(1, line)}</p>" for line in document.pages[0] if line.role == "abstract"
    )

    section_bodies: list[str] = []
    for index, (number, heading) in enumerate(_SYNTHETIC_SECTIONS):
        page = 2 + index
        lines = document.pages[page - 1]
        head_line = next((line for line in lines if line.role == "head"), None)
        head_coords = _coords(page, head_line.line if head_line is not None else 0)
        head_xml = f'<head n="{number}" coords="{head_coords}">{_xml_escape(heading)}</head>'
        sentences = "".join(sentence_xml(page, line) for line in lines if line.role == "body")
        section_bodies.append(f"<div>{head_xml}<p>{sentences}</p></div>")

    bibl_entries: list[str] = []
    for (
        key,
        ref_title,
        authors,
        ref_year,
        doi,
        venue,
        ref_url,
        volume,
        first_page,
        last_page,
    ) in refs:
        author_xml = "".join(
            f'<author><persName><forename type="first">{_xml_escape(name.split()[0])}</forename>'
            f"<surname>{_xml_escape(name.split()[-1])}</surname></persName></author>"
            for name in authors
        )
        doi_xml = f'<idno type="DOI">{_xml_escape(doi)}</idno>' if doi else ""
        url_xml = f'<ptr target="{_xml_escape(ref_url)}"/>' if ref_url else ""
        # A title-less reference (R3 demo): an empty analytic title, so the parser keeps
        # title=None and the venue in the monogr — the PNAS-style shape.
        title_xml = (
            f'<title level="a" type="main">{_xml_escape(ref_title)}</title>'
            if ref_title is not None
            else '<title level="a" type="main"></title>'
        )
        analytic = f"<analytic>{title_xml}{author_xml}</analytic>"
        scopes_xml = ""
        if volume:
            scopes_xml += f'<biblScope unit="volume">{_xml_escape(volume)}</biblScope>'
        if first_page or last_page:
            attrs = ""
            if first_page:
                attrs += f' from="{_xml_escape(first_page)}"'
            if last_page:
                attrs += f' to="{_xml_escape(last_page)}"'
            text = (
                f"{first_page}-{last_page}"
                if first_page and last_page
                else (first_page or last_page or "")
            )
            scopes_xml += f'<biblScope unit="page"{attrs}>{_xml_escape(text)}</biblScope>'
        imprint = (
            f'<imprint><date type="published" when="{ref_year or document.year}">'
            f"{ref_year or document.year}</date>{scopes_xml}</imprint>"
        )
        bibl_entries.append(
            f'<biblStruct status="extracted" xml:id="{key}">'
            f"{analytic}"
            f'<monogr><title level="m">{_xml_escape(venue)}</title>{doi_xml}{url_xml}{imprint}'
            f"</monogr>"
            "</biblStruct>"
        )

    title = document.title
    year = document.year
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xml:space="preserve" xmlns="http://www.tei-c.org/ns/1.0" xmlns:xlink="http://www.w3.org/1999/xlink">
  <teiHeader xml:lang="en">
    <fileDesc>
      <titleStmt><title level="a" type="main">{_xml_escape(title)}</title></titleStmt>
      <publicationStmt><publisher/><availability status="unknown"><licence/></availability>
        <date type="published" when="{year}">{year}</date></publicationStmt>
      <sourceDesc><biblStruct status="extracted">
        <analytic><title level="a" type="main">{_xml_escape(title)}</title></analytic>
        <monogr><imprint><date type="published" when="{year}">{year}</date></imprint></monogr>
      </biblStruct></sourceDesc>
    </fileDesc>
    <encodingDesc><appInfo>
      <application version="{grobid_version}" ident="GROBID" when="2026-11-28T00:00+0000">
        <desc>GROBID - mock (paperz T18 synthetic TEI)</desc>
        <label type="revision">{grobid_version}</label>
        <label type="parameters">consolidateCitations=0, consolidateHeader=0,
          segmentSentences=1, generateTeiCoordinates=[ref, s, head]</label>
        <ref target="https://github.com/kermitt2/grobid"/>
      </application>
    </appInfo></encodingDesc>
    <profileDesc><abstract><div>{abstract}</div></abstract></profileDesc>
  </teiHeader>
  <text xml:lang="en">
    <body>{"".join(section_bodies)}</body>
    <back><listBibl>{"".join(bibl_entries)}</listBibl></back>
  </text>
</TEI>
"""


# --- HTTP routes -------------------------------------------------------------------


def attach_grobid_routes(
    app: FastAPI,
    *,
    tei_index: dict[str, TeiEntry],
    synthetic: bool,
    reference_factory: Callable[[str], list[dict[str, Any]]] | None = None,
    on_miss: Callable[[dict[str, Any]], None] | None = None,
    grobid_version: str | None = None,
) -> None:
    """Mount the mock GROBID endpoints on ``app`` at ``/grobid/api/...`` and ``/api/...``
    (call before any catch-all route)."""
    version = grobid_version or grobid_version_of(tei_index)

    async def isalive() -> PlainTextResponse:
        return PlainTextResponse("true")

    async def get_version() -> JSONResponse:
        return JSONResponse({"version": version, "revision": version})

    async def process_fulltext(request: Request) -> Response:
        form = await request.form()
        upload = form.get("input")
        if upload is None or not hasattr(upload, "read"):
            return PlainTextResponse(
                "The input file is missing: multipart field 'input' is required", status_code=400
            )
        pdf = await upload.read()
        if not pdf.startswith(b"%PDF"):
            return PlainTextResponse("The input file is not a valid PDF document", status_code=400)
        sha = sha256_hex(pdf)
        entry = tei_index.get(sha)
        if entry is not None:
            logger.info("mock grobid: serving recorded TEI fixture for pdf sha256 %s", sha[:12])
            return Response(content=entry.tei, media_type="application/xml")
        if synthetic:
            tei = synthetic_tei(pdf, reference_factory=reference_factory, grobid_version=version)
            logger.info("mock grobid: synthetic TEI for pdf sha256 %s", sha[:12])
            return Response(content=tei, media_type="application/xml")
        logger.warning(
            "MOCK GROBID MISS: no TEI fixture for pdf sha256 %s (record it with "
            "`python -m paperz.devtools.record_grobid` or run with --synthetic)",
            sha,
        )
        if on_miss is not None:
            on_miss(
                {
                    "method": "POST",
                    "host": "grobid",
                    "path": "/api/processFulltextDocument",
                    "pdf_sha256": sha,
                }
            )
        return JSONResponse(
            status_code=404,
            content={"error": "no TEI fixture for this pdf sha256", "pdf_sha256": sha},
        )

    handlers: dict[str, Any] = {
        "isalive": isalive,
        "version": get_version,
        "processFulltextDocument": process_fulltext,
    }
    for name in GROBID_API_PATHS:
        handler = handlers[name]
        methods = ["POST"] if name == "processFulltextDocument" else ["GET"]
        for prefix in ("/grobid", ""):
            app.add_api_route(
                f"{prefix}/api/{name}", handler, methods=methods, include_in_schema=False
            )
