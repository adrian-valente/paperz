"""Mock GROBID service (T18): serve T15's recorded TEI fixtures by PDF sha256, with a
deterministic synthetic-TEI fallback in ``--synthetic`` mode.

Mounted by :mod:`paperz.devtools.mock_sources` under the paths the E2E stack points at
(``PAPERZ_GROBID_URL=http://mock:8099/grobid``, so requests arrive as ``/grobid/api/...``; the
bare ``/api/...`` spelling is served too, for a base URL without the ``/grobid`` prefix):

- ``GET /api/isalive`` -> ``200`` plain text ``true`` (what GROBID's healthcheck expects);
- ``GET /api/version`` -> JSON like the real 0.9.x one (``{"version": ..., "revision": ...}``);
- ``POST /api/processFulltextDocument`` (multipart ``input`` file field, plus the usual form
  fields, which are ignored): the uploaded PDF's sha256 is looked up in
  ``tests/fixtures/grobid.manifest.json``; a hit returns that fixture's TEI verbatim
  (``application/xml``). Otherwise, in ``--synthetic`` mode, :func:`synthetic_tei` builds a small
  but non-trivial deterministic TEI document (title, abstract, introduction/methods/results/
  discussion/data-availability/code-availability sections, a reference list derived from what
  the mock's synthetic S2 papers cite, and in-text ``<ref type="bibr">`` mentions with
  coordinates) that :func:`paperz.parsing.tei.parse_tei` parses into sections, references and
  citation mentions. Non-PDF input gets ``400`` like GROBID; an unknown PDF sha256 outside
  synthetic mode is a loud miss (404), so a missing fixture is easy to spot.

This module is a dev tool: it is only mounted by :mod:`paperz.devtools.mock_sources`.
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
    "GROBID_API_PATHS",
    "TeiEntry",
    "attach_grobid_routes",
    "load_tei_index",
    "synthetic_tei",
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


# --- synthetic TEI (T18, --synthetic fallback) ------------------------------------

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
    from the sha256. The document parses with :func:`paperz.parsing.tei.parse_tei` into a title,
    an abstract, six sections (intro/methods/results/discussion/data/code availability), the
    reference list, and in-text ``<ref type="bibr">`` mentions with coordinates.
    """
    seed = _pdf_seed(pdf)
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    short = digest[:8]
    references = (
        reference_factory(seed) if reference_factory is not None else _generic_references(seed)
    )
    refs: list[tuple[str, str, list[str], int | None, str | None, str]] = []
    for i, item in enumerate(references[:8]):
        title, authors, year, doi, venue = _reference_fields(item)
        refs.append((f"b{i}", title, authors, year, doi, venue))
    if not refs:
        title, authors, year, doi, venue = _reference_fields({})
        refs.append(("b0", title, authors, year, doi, venue))

    title = f"Synthetic mock paper {short} on deterministic parsing"
    year = 2018 + int(digest[:2], 16) % 7

    def sentence(page: int, line: int, text: str, refs_in: Sequence[str] = ()) -> str:
        body = _xml_escape(text)
        for ref_key in refs_in:
            body += (
                f'<ref type="bibr" coords="{_coords(page, line)}" target="#{ref_key}">'
                f"[{ref_key[1:]}]</ref>"
            )
        return f'<s coords="{_coords(page, line)}">{body}.</s>'

    abstract_text_1 = (
        "This synthetic abstract exists only inside the paperz mock GROBID service and "
        f"describes mock paper {short}"
    )
    abstract_text_2 = "It is deterministic per PDF and parses into a non-trivial document"
    abstract = f"<p>{sentence(1, 1, abstract_text_1)}</p><p>{sentence(1, 2, abstract_text_2)}</p>"

    section_bodies: list[str] = []
    for index, (number, heading) in enumerate(_SYNTHETIC_SECTIONS):
        page = 1 + index
        mentions = (
            tuple(ref[0] for ref in refs[: max(1, len(refs) - index)][:2]) if index < 4 else ()
        )
        sentences = [
            sentence(
                page,
                1,
                f"Section {number} ({heading.lower()}) of synthetic paper {short} summarises the "
                "mock evidence",
                mentions,
            ),
            sentence(
                page,
                2,
                "Further synthetic sentences keep the section text non-trivial for chunking and "
                "context extraction",
                (refs[-1][0],) if index in (2, 3) else (),
            ),
        ]
        section_bodies.append(
            f'<div><head n="{number}" coords="{_coords(page, 0)}">{heading}</head>'
            f"<p>{''.join(sentences)}</p></div>"
        )
    # A multi-target mention (a citation pair) in the results section.
    if len(refs) >= 2:
        pair = (
            f'<ref type="bibr" coords="{_coords(3, 3)}" target="#{refs[0][0]} #{refs[1][0]}">'
            f"[{refs[0][0][1:]}, {refs[1][0][1:]}]</ref>"
        )
        pair_sentence = f'<s coords="{_coords(3, 3)}">Related work is cited together {pair}.</s>'
        section_bodies[2] = section_bodies[2].replace("</p>", f"{pair_sentence}</p>")

    bibl_entries: list[str] = []
    for key, ref_title, authors, ref_year, doi, venue in refs:
        author_xml = "".join(
            f'<author><persName><forename type="first">{_xml_escape(name.split()[0])}</forename>'
            f"<surname>{_xml_escape(name.split()[-1])}</surname></persName></author>"
            for name in authors
        )
        doi_xml = f'<idno type="DOI">{_xml_escape(doi)}</idno>' if doi else ""
        analytic = (
            f'<analytic><title level="a" type="main">{_xml_escape(ref_title)}</title>'
            f"{author_xml}</analytic>"
        )
        imprint = (
            f'<imprint><date type="published" when="{ref_year or year}">'
            f"{ref_year or year}</date></imprint>"
        )
        bibl_entries.append(
            f'<biblStruct status="extracted" xml:id="{key}">'
            f"{analytic}"
            f'<monogr><title level="m">{_xml_escape(venue)}</title>{doi_xml}{imprint}</monogr>'
            "</biblStruct>"
        )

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
