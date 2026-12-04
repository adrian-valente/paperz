"""Tests for the T49 E2E mock changes: the realistic synthetic PDF and its agreement with the
synthetic TEI (planning/2026-12-04-sprint-4.md, T49 "Realistic PDF for the reader").

In synthetic mode a PDF-shaped URL no recorded TEI fixture claims gets
:func:`paperz.devtools.mock_sources.make_synthetic_pdf` — a deterministic multi-page PDF whose
text is the shared :func:`paperz.devtools.mock_grobid.synthetic_document` for that URL, the same
model :func:`~paperz.devtools.mock_grobid.synthetic_tei` turns into TEI. These tests pin:

- the PDF is structurally valid (xref offsets point at the objects), > 10 KB, deterministic and
  unique per URL, with at least 3 pages of several Helvetica text lines each, plain ASCII;
- every line the PDF draws on page *p* is the document's line for page *p*, and every section
  the parsed TEI yields sits on the page its coords say with its sentences among that page's
  lines — so chunks' ``page_from``/``page_to`` and the reader's text layer match;
- the data-availability section is a single sentence whose chunk text is exactly that one PDF
  line, and it carries the only standalone 8-hex token in the PDF — the E2E full-text query word
  (one chunk) and the exact ``mode=semantic`` query text (the mock LLM's embeddings are
  :func:`~paperz.contracts.fakes.fake_embedding`, so a query embeds to a chunk's vector only when
  the texts are identical);
- :func:`~paperz.devtools.mock_sources.generated_pdf_bytes` keeps the legacy one-page PDF for
  URLs whose sha256 is a recorded TEI fixture (the recorded-fixtures path is untouched) and
  serves the multi-page synthetic PDF for everything else in synthetic mode.

No network, no running GROBID, no real LLM.
"""

import hashlib
import json
import re

import httpx
from fastapi import FastAPI

from paperz.contracts.blobstore import sha256_hex
from paperz.devtools.mock_grobid import load_tei_index, synthetic_document, synthetic_tei
from paperz.devtools.mock_sources import (
    DEFAULT_FIXTURES_DIR,
    create_app,
    generated_pdf_bytes,
    make_mock_pdf,
    make_synthetic_pdf,
    synthetic_reference_items,
)
from paperz.parsing.tei import parse_tei
from paperz.pipeline.chunking import build_chunks

URL = "https://oa-mirror.example.org/pdf/0123456789abcdef.pdf"
OTHER_URL = "https://cdn.unpaywall.example.org/pdf/fedcba9876543210.pdf"

_TJ_LINE_RE = re.compile(rb"\(((?:[^()\\]|\\.)*)\) Tj")
_PAGE_OBJ_RE = re.compile(rb"/Type /Page[^s]")
_STREAM_RE = re.compile(rb"stream\n(.*?)\nendstream", re.S)
_HEX_TOKEN_RE = re.compile(r"\b[0-9a-f]{8}\b")


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock.test")


def _pdf_lines_per_page(pdf: bytes) -> list[list[str]]:
    """The text lines each content stream draws, in page order (one ``Tj`` per line)."""
    return [
        [match.decode("ascii") for match in _TJ_LINE_RE.findall(stream)]
        for stream in _STREAM_RE.findall(pdf)
    ]


def _assert_valid_xref(pdf: bytes) -> None:
    assert pdf.startswith(b"%PDF-") and b"%%EOF" in pdf
    startxref = int(pdf.rsplit(b"startxref\n", 1)[1].split(b"\n", 1)[0])
    assert pdf[startxref : startxref + 4] == b"xref"
    xref_section = pdf[startxref:].split(b"\n")
    count = int(xref_section[1].split()[1])
    for entry in xref_section[2 : 2 + count]:
        offset, _, flag = entry.split()
        if flag == b"n":
            assert re.match(rb"\d+ 0 obj", pdf[int(offset) :])


# --- the synthetic PDF itself ------------------------------------------------------------


def test_make_synthetic_pdf_is_valid_sized_deterministic_and_unique() -> None:
    pdf = make_synthetic_pdf(URL)
    other = make_synthetic_pdf(OTHER_URL)
    for candidate in (pdf, other):
        assert len(candidate) > 10 * 1024
        _assert_valid_xref(candidate)
    assert pdf == make_synthetic_pdf(URL)
    assert pdf != other
    assert hashlib.sha256(pdf).hexdigest() != hashlib.sha256(other).hexdigest()


def test_make_synthetic_pdf_has_at_least_3_pages_of_several_ascii_lines() -> None:
    pdf = make_synthetic_pdf(URL)
    page_count = len(_PAGE_OBJ_RE.findall(pdf))
    lines_per_page = _pdf_lines_per_page(pdf)
    assert page_count >= 3
    assert len(lines_per_page) == page_count
    for lines in lines_per_page:
        assert len(lines) >= 3  # several lines per page
        for line in lines:
            line.encode("ascii")  # plain ASCII, so pdf.js's Helvetica text layer shows it verbatim
            assert "\\" not in line


def test_synthetic_pdf_draws_exactly_the_document_lines() -> None:
    """Every page's drawn lines are the shared document's lines for that page, in order (the ref
    keys come from the S2 generator, exactly as :func:`make_synthetic_pdf` derives them)."""
    pdf = make_synthetic_pdf(URL)
    items = synthetic_reference_items(URL)
    keys = [f"b{i}" for i in range(min(8, len(items)))]
    document = synthetic_document(URL, ref_keys=keys)
    lines_per_page = _pdf_lines_per_page(pdf)
    assert len(lines_per_page) == len(document.pages)
    for page_number, (page, drawn) in enumerate(
        zip(document.pages, lines_per_page, strict=True), start=1
    ):
        assert drawn == [line.text for line in page], f"page {page_number}"


def test_only_one_standalone_hex_token_in_the_whole_pdf() -> None:
    """The E2E full-text query word: exactly one standalone 8-hex token (longer hex runs inside
    the marker line's URL/digest do not count)."""
    tokens = [
        token
        for lines in _pdf_lines_per_page(make_synthetic_pdf(URL))
        for line in lines
        for token in _HEX_TOKEN_RE.findall(line)
    ]
    assert len(tokens) == 1


def test_synthetic_pdf_has_an_outline_with_one_entry_per_section() -> None:
    """The reader's outline panel gets one entry per section, targeting that section's page
    object (page p's object is ``2 * p + 2``: pages interleave with their content streams)."""
    pdf = make_synthetic_pdf(URL)
    titles = [match.decode("ascii") for match in re.findall(rb"/Title \(([^)]*)\)", pdf)]
    dests = [int(match) for match in re.findall(rb"/Dest \[(\d+) 0 R /Fit\]", pdf)]
    assert titles == [
        "1 Introduction",
        "2 Methods",
        "3 Results",
        "4 Discussion",
        "5 Data Availability",
        "6 Code Availability",
    ]
    assert dests == [2 * page + 2 for page in range(2, 8)]
    assert re.search(rb"/Type /Outlines /First \d+ 0 R /Last \d+ 0 R /Count 6", pdf)


# --- PDF and TEI agreement -----------------------------------------------------------------


def test_synthetic_tei_sentences_sit_on_the_pages_their_coords_say() -> None:
    """The parsed synthetic TEI's sections and abstract are on the PDF pages their coords name,
    with their sentences among that page's drawn lines."""
    pdf = make_synthetic_pdf(URL)
    tei = synthetic_tei(pdf, reference_factory=synthetic_reference_items)
    assert tei == synthetic_tei(pdf, reference_factory=synthetic_reference_items)
    doc = parse_tei(tei)
    lines_per_page = _pdf_lines_per_page(pdf)

    abstract_section = next(s for s in doc.sections if s.heading is None)
    assert abstract_section.page_from == 1 and abstract_section.page_to == 1
    page_one = " ".join(lines_per_page[0])
    for sentence in abstract_section.text.split(". "):
        assert (sentence if sentence.endswith(".") else sentence + ".") in page_one

    assert len(doc.sections) >= 7
    for section in doc.sections:
        if section.page_from is None:
            continue
        assert section.page_from == section.page_to
        page_lines = " ".join(lines_per_page[section.page_from - 1])
        for sentence in section.text.split(". "):
            assert (sentence if sentence.endswith(".") else sentence + ".") in page_lines, (
                section.heading
            )
    assert len(doc.mentions) >= 3
    assert all(mention.page is not None for mention in doc.mentions)


def test_data_availability_chunk_is_exactly_one_pdf_line() -> None:
    """The single-sentence data-availability section chunks to exactly its one PDF line, on the
    page its coords say — the E2E's exact ``mode=semantic`` query text (the mock LLM's embeddings
    are hash-based, so only an identical text shares a chunk's vector)."""
    pdf = make_synthetic_pdf(URL)
    doc = parse_tei(synthetic_tei(pdf, reference_factory=synthetic_reference_items))
    chunks = build_chunks(doc.sections, mentions=doc.mentions)
    data_section = next(s for s in doc.sections if s.heading == "Data Availability")
    data_chunks = [c for c in chunks if c.section_ordinal == data_section.ordinal]
    assert len(data_chunks) == 1
    chunk = data_chunks[0]
    assert chunk.page_from == chunk.page_to == 6
    tokens = _HEX_TOKEN_RE.findall(chunk.text)
    assert len(tokens) == 1
    page_six_lines = _pdf_lines_per_page(pdf)[5]
    assert chunk.text in page_six_lines
    assert chunk.text == next(line for line in page_six_lines if tokens[0] in line)


# --- serving: recorded fixtures untouched, synthetic mode gets the multi-page PDF ----------


def test_generated_pdf_bytes_prefers_recorded_fixture_bytes() -> None:
    legacy = make_mock_pdf(URL)
    recorded_index: dict[str, object] = {sha256_hex(legacy): object()}
    assert generated_pdf_bytes(URL, synthetic=True, tei_index=recorded_index) == legacy
    assert generated_pdf_bytes(URL, synthetic=False, tei_index={}) == legacy
    assert generated_pdf_bytes(URL, synthetic=True, tei_index={}) == make_synthetic_pdf(URL)


def test_recorded_manifest_shas_do_not_collide_with_synthetic_pdfs() -> None:
    """Guard for the recorded-fixtures path: the manifest's shas were recorded from real PDFs;
    the synthetic PDFs for the test URLs must not hash to any of them, so a recorded URL keeps
    its recorded TEI even though synthetic mode is on."""
    tei_index = load_tei_index(DEFAULT_FIXTURES_DIR)
    assert tei_index, "the recorded manifest should load"
    manifest = json.loads((DEFAULT_FIXTURES_DIR / "grobid.manifest.json").read_text())
    entries = manifest.get("fixtures", manifest)
    recorded_shas = {str(meta["pdf_sha256"]) for meta in entries.values() if isinstance(meta, dict)}
    assert recorded_shas
    for url in (URL, OTHER_URL):
        assert sha256_hex(make_synthetic_pdf(url)) not in recorded_shas
        assert sha256_hex(make_mock_pdf(url)) not in recorded_shas


async def test_synthetic_mode_serves_the_multi_page_pdf_and_matching_tei() -> None:
    """End to end through the ASGI app: an unknown PDF-shaped URL gets the multi-page synthetic
    PDF, and posting those exact bytes to the mock GROBID yields a TEI whose sections sit on the
    PDF's pages with their sentences among the drawn lines."""
    app = create_app(synthetic=True)
    async with _client(app) as client:
        response = await client.get("/_/oa-mirror.example.org/pdf/0123456789abcdef.pdf")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/pdf"
        pdf = response.content
        assert len(_PAGE_OBJ_RE.findall(pdf)) >= 3

        grobid = await client.post(
            "/grobid/api/processFulltextDocument",
            files={"input": ("paper.pdf", pdf, "application/pdf")},
        )
        assert grobid.status_code == 200
        doc = parse_tei(grobid.text)
        lines_per_page = _pdf_lines_per_page(pdf)
        assert len(lines_per_page) >= 3
        for section in doc.sections:
            if section.page_from is None:
                continue
            page_lines = " ".join(lines_per_page[section.page_from - 1])
            for sentence in section.text.split(". "):
                assert (sentence if sentence.endswith(".") else sentence + ".") in page_lines
