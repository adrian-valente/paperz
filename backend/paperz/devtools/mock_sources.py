"""Mock sources service (T12a): serve T3's recorded fixtures over HTTP, for dev and E2E.

Run it from ``backend/``:

    python -m paperz.devtools.mock_sources --port 8099 [--delay-ms N]

and point the running app at it with ``PAPERZ_HTTP_MOCK_URL=http://localhost:8099``:
:func:`paperz.core.http.create_http_client` then rewrites every outbound request (all six
source clients *and* PDF downloads) to ``GET {mock}/_/{host}{path}?{query}``, which this
service answers from ``backend/tests/fixtures/<source>/*.json`` — no live network.

Behaviour:

- Fixture matching mirrors ``tests/fixture_support.py``: key = (host, method, path, query
  params minus email/api-key params), read from the raw (still percent-encoded) ASGI path so
  e.g. Crossref's ``%2F`` in DOIs matches the recorded URLs.
- ``POST /graph/v1/paper/batch`` whose requested ids are **all** unknown (no recorded paper
  fixture for any of them) gets the live API's ``400 {"error": "No valid paper ids given"}``,
  not the recorded batch fixture; in ``--synthetic`` mode every id is known by
  construction, so the per-id synthetic answers apply.
- Requests no fixture covers whose path looks like a PDF (``/pdf/``, ``.pdf``, arXiv/PMC/
  Europe PMC render URLs such as ``?pdf=render``) get a small but **valid** generated PDF
  (> 10 KB, ``%PDF-`` header, unique content per URL so sha256 differs), served as
  ``application/pdf`` — enough for the PDF fetch step's validation and sha256 storage. URLs whose
  legacy PDF sha256 is a recorded GROBID fixture keep those exact bytes; in ``--synthetic``
  mode every other URL instead gets a realistic **multi-page** PDF
  (:func:`make_synthetic_pdf`) whose text is the same synthetic document the mock GROBID turns
  into TEI, so the reader's text layer and the parsed chunks agree.
- Any other unknown request returns 404 and is logged loudly (and listed at ``GET /misses``),
  so a missing fixture is easy to spot.
- ``--delay-ms N`` adds latency to every response, so queue behaviour is observable in E2E.
- ``--synthetic`` (opt-in) additionally answers otherwise-unknown lookups with
  deterministic synthetic papers derived from a hash of the identifier — see
  :ref:`synthetic mode below <synthetic-mode>`. Recorded fixtures always win.

.. _synthetic-mode:

Synthetic mode
--------------

The recorded fixtures only cover six papers; once the ``references`` step reaches references
that have no fixture, lookups 404. With ``--synthetic``, any request no fixture covers is
answered by a small deterministic generator keyed on a hash of the identifier instead:
deterministic generator keyed on a hash of the identifier instead:

- S2 ``/paper/{id}``, ``/paper/{id}/references``, ``POST /paper/batch`` and
  ``/paper/search/match`` (title search; the answer's title is the query itself) (answered **per
  requested id**, from the recorded single-paper fixtures when one exists for that id, so batch
  responses always match the requested length; when the batch's ``fields`` ask for
  ``references.*``, each paper object also carries its reference list **embedded** as bare paper
  objects — derived from the recorded ``/references`` fixture for that id when one exists, else
  from the synthetic generator);
- Crossref ``/works/{doi}``, ``/works?query.bibliographic`` (always no match — this endpoint
  also answers the R3 citation-candidates method) and
  ``/works?filter=alternative-id:<PII>`` (exactly one synthetic work whose DOI derives from the
  PII; Elsevier PII URLs are resolved through this filter), arXiv ``/api/query``, bioRxiv
  ``/details/...``, NCBI ``esummary``/``efetch``/**``ecitmatch``** (R3 citation-key match:
  ``NOT_FOUND`` for every citation except the one demo title-less reference, which gets a
  synthetic PMID whose esummary record passes the acceptance rule), Europe PMC ``/search``,
  Unpaywall ``/v2/{doi}``, DataCite ``/dois/{doi}`` (a deterministic synthetic record for the
  :data:`SYNTHETIC_DATACITE_DOI_PREFIX` DOIs, 404 otherwise);
- any other unknown GET gets a landing page whose ``citation_doi`` meta tag
  :func:`paperz.pipeline.resolve_url.resolve_unresolved_url` can read.

Each synthetic paper has 3-5 references (so a library paper's reference metadata fetch stays
small — tens of papers, not thousands), and whether it is open access is a hash decision, so
some papers carry PDF candidates (served by the generated-PDF route above) and some are paywalled
(no OA candidate, so ``needs_pdf`` happens). Every reference list is guaranteed to contain at
least one paywalled DOI. Everything is deterministic: the same identifier always yields the
same paper.

The same service also mocks **GROBID** and the **LLM provider**, so the E2E stack
runs the full parse + analyze pipeline with no real services (``docker-compose.e2e.yml`` points
``PAPERZ_GROBID_URL`` at ``http://mock:8099/grobid`` and ``PAPERZ_LLM_API_BASE`` at
``http://mock:8099/llm/v1``):

- ``GET /grobid/api/isalive``, ``GET /grobid/api/version`` and
  ``POST /grobid/api/processFulltextDocument`` (see :mod:`paperz.devtools.mock_grobid`): the
  recorded TEI under ``tests/fixtures/grobid/`` is served by PDF sha256 (per
  ``tests/fixtures/grobid.manifest.json``); in ``--synthetic`` mode any other PDF gets a small
  deterministic synthetic TEI that parses into a non-trivial document;
- ``POST /llm/v1/chat/completions`` and ``POST /llm/v1/embeddings`` (with or without the ``/v1``
  segment; see :mod:`paperz.devtools.mock_llm`): schema-valid deterministic JSON answers for the
  requested ``response_format`` and deterministic 1024-dim embeddings.

This module is a dev tool: it is never imported by the API or the worker.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from paperz.contracts.blobstore import sha256_hex
from paperz.core.http import SENSITIVE_QUERY_PARAMS
from paperz.devtools.mock_grobid import (
    DEMO_KEY_AUTHORS,
    DEMO_KEY_FIRST_PAGE,
    DEMO_KEY_LAST_PAGE,
    DEMO_KEY_PMID,
    DEMO_KEY_VENUE,
    DEMO_KEY_VOLUME,
    DEMO_KEY_YEAR,
    SYNTH_TITLE_WORDS,
    SyntheticDocument,
    attach_grobid_routes,
    grobid_version_of,
    load_tei_index,
    synth_hash,
    synth_int,
    synthetic_document,
    synthetic_title,
    synthetic_year,
)
from paperz.devtools.mock_llm import attach_llm_routes

# The synthetic hash primitives live in :mod:`paperz.devtools.mock_grobid` (the mock TEI and the
# mock S2 answers derive from one generator); these aliases keep the names used below.
_TITLE_WORDS = SYNTH_TITLE_WORDS
_synth_hash = synth_hash
_synth_int = synth_int
_synthetic_title = synthetic_title
_synthetic_year = synthetic_year

logger = logging.getLogger("paperz.devtools.mock_sources")

DEFAULT_FIXTURES_DIR = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
DEFAULT_PORT = 8099

# The mock prefix installed by core.http.MockSourcesTransport: {mock}/_/{host}{path}?{query}
MOCK_PREFIX = "_"

HTTP_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

# (host, method, raw path, scrubbed query params) — same shape as tests/fixture_support.py.
FixtureKey = tuple[str, str, str, tuple[tuple[str, str], ...]]

# Generated PDFs are padded to comfortably exceed the PDF fetch step's 10 KB minimum
# (``paperz.pipeline.pdf_fetch.MIN_PDF_BYTES``).
PDF_MIN_BYTES = 10 * 1024
PDF_PAD_CHARS = 12_000

MAX_MISSES_REMEMBERED = 1_000


def scrub_params(query: str) -> tuple[tuple[str, str], ...]:
    """Query params as a sorted tuple, with email/api-key params dropped (design §13.1)."""
    return tuple(
        sorted(
            (k, v)
            for k, v in parse_qsl(query, keep_blank_values=True)
            if k.lower() not in SENSITIVE_QUERY_PARAMS
        )
    )


def fixture_key(host: str, method: str, raw_path: str, query: str) -> FixtureKey:
    """The match key of one original request (``raw_path`` still percent-encoded)."""
    return (host.lower(), method.upper(), raw_path, scrub_params(query))


def _key_of_envelope(envelope: dict[str, Any]) -> FixtureKey:
    request = envelope["request"]
    parts = urlsplit(request["url"])
    return fixture_key(parts.hostname or "", request["method"], parts.path, parts.query)


def build_fixture_index(fixtures_dir: Path) -> dict[FixtureKey, dict[str, Any]]:
    """Map every recorded fixture envelope to its match key."""
    index: dict[FixtureKey, dict[str, Any]] = {}
    for source_dir in sorted(fixtures_dir.iterdir()):
        if not source_dir.is_dir():
            continue
        for path in sorted(source_dir.glob("*.json")):
            envelope: dict[str, Any] = json.loads(path.read_text())
            key = _key_of_envelope(envelope)
            if key in index:
                logger.warning("duplicate fixture key %s (%s)", key, path.name)
            index[key] = envelope
    return index


def looks_like_pdf(path: str, query: str) -> bool:
    """Whether an unmatched request looks like a PDF download.

    Covers ``/pdf/...`` (arXiv, PMC, publisher ``.../pdf`` endpoints), ``*.pdf`` files, and
    Europe PMC's render URLs (``.../articles/PMC...?pdf=render``).
    """
    lowered = path.lower()
    if lowered.endswith(".pdf") or lowered.endswith("pdf"):
        return True
    if "pdf" in lowered.split("/"):
        return True
    return any(k.lower() == "pdf" for k, _ in parse_qsl(query, keep_blank_values=True))


def _pdf_escape(text: str) -> bytes:
    out = bytearray()
    for char in text:
        if char in "\\()":
            out += b"\\" + char.encode("ascii")
        elif 32 <= ord(char) <= 126:
            out += char.encode("ascii")
        else:
            out += b"?"
    return bytes(out)


def make_mock_pdf(url: str) -> bytes:
    """A small but structurally valid one-page PDF for ``url``.

    Deterministic per URL (sha256 of the URL is embedded in the content and the padding), and
    always larger than :data:`PDF_MIN_BYTES`, so two different URLs yield different files.

    This is the **legacy** generated PDF: its bytes are what the recorded GROBID fixtures'
    ``pdf_sha256`` entries were recorded from, so any URL whose legacy sha256 is in the TEI
    index must keep getting exactly these bytes (see :func:`generated_pdf_bytes`).
    """
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    content = (
        b"BT /F1 10 Tf 40 750 Td 16 TL ("
        + _pdf_escape(f"paperz mock sources PDF - url: {url} - sha256(url): {digest}")
        + b") Tj ET"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    # A comment line pads the file past 10 KB and makes it unique per URL.
    out += b"% mock-pdf " + digest.encode("ascii") + b" " + b"x" * PDF_PAD_CHARS + b"\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    result = bytes(out)
    assert result.startswith(b"%PDF-") and len(result) > PDF_MIN_BYTES
    return result


# --- synthetic multi-page PDF -----------------------------------------------------------
#
# In synthetic mode, a PDF-shaped URL that no recorded TEI fixture claims gets a realistic
# multi-page PDF whose text is the synthetic document for that URL — the very same model the
# mock GROBID turns into TEI (:func:`paperz.devtools.mock_grobid.synthetic_document`), so the
# stored PDF's text layer, the chunks' text and their ``page_from``/``page_to`` all agree.

#: Page geometry of the synthetic PDFs (US Letter, like the legacy one-page PDF).
_SYN_PAGE_WIDTH = 612
_SYN_PAGE_HEIGHT = 792
_SYN_TEXT_X = 72
_SYN_TEXT_TOP_Y = 740
_SYN_LINE_HEIGHT = 16
_SYN_FONT_SIZE = 10


def _render_synthetic_pdf(document: SyntheticDocument, url: str) -> bytes:
    """Render ``document`` as a valid multi-page PDF: every line one Helvetica text line on the
    page its coords say (page 1 = ``document.pages[0]``), plain ASCII, several lines per page."""
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"",  # the pages object, filled below once the kid refs are known
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    kids: list[str] = []
    for lines in document.pages:
        page_obj = len(objects) + 1
        content_obj = page_obj + 1
        kids.append(f"{page_obj} 0 R")
        stream = bytearray()
        for line in lines:
            y = _SYN_TEXT_TOP_Y - line.line * _SYN_LINE_HEIGHT
            stream += (
                f"BT /F1 {_SYN_FONT_SIZE} Tf {_SYN_TEXT_X} {y} Td "
                f"({_pdf_escape(line.text).decode('ascii')}) Tj ET\n"
            ).encode("ascii")
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {_SYN_PAGE_WIDTH} {_SYN_PAGE_HEIGHT}] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj} 0 R >>".encode()
        )
        objects.append(
            b"<< /Length "
            + str(len(stream)).encode()
            + b" >>\nstream\n"
            + bytes(stream)
            + b"endstream"
        )
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(document.pages)} >>".encode()
    )
    # A simple outline (table of contents): one entry per section head, targeting its page —
    # the reader's outline panel lists these and navigates to the page on click.
    heads = [
        (page_number, next(line for line in lines if line.role == "head"))
        for page_number, lines in enumerate(document.pages, start=1)
        if any(line.role == "head" for line in lines)
    ]
    outline_root = len(objects) + 1  # object numbers are 1-based: index + 1
    objects.append(b"")  # the outline root, filled below once the items are known
    first_item = outline_root + 1
    for index, (page_number, head) in enumerate(heads):
        page_obj = 4 + 2 * (page_number - 1)  # page objects interleave with their content streams
        item = (
            f"<< /Title ({_pdf_escape(head.text[:-1]).decode('ascii')}) /Parent {outline_root} 0 R "
            f"/Dest [{page_obj} 0 R /Fit]"
        )
        if index > 0:
            item += f" /Prev {first_item + index - 1} 0 R"
        if index < len(heads) - 1:
            item += f" /Next {first_item + index + 1} 0 R"
        objects.append((item + " >>").encode())
    objects[outline_root - 1] = (
        f"<< /Type /Outlines /First {first_item} 0 R /Last {first_item + len(heads) - 1} 0 R "
        f"/Count {len(heads)} >>"
    ).encode()
    objects[0] = f"<< /Type /Catalog /Pages 2 0 R /Outlines {outline_root} 0 R >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    # A comment line pads the file past 10 KB, makes it unique per URL, and carries the source
    # URL marker the mock GROBID extracts to find this PDF's seed.
    out += b"% mock-pdf-synthetic " + digest.encode("ascii") + b" " + b"x" * PDF_PAD_CHARS + b"\n"
    out += f"% paperz mock sources PDF - url: {url} - sha256(url): {digest}\n".encode("ascii")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
    ).encode()
    result = bytes(out)
    assert result.startswith(b"%PDF-") and len(result) > PDF_MIN_BYTES
    return result


def make_synthetic_pdf(url: str) -> bytes:
    """The realistic multi-page synthetic PDF for ``url`` (synthetic mode only).

    Deterministic per URL and larger than :data:`PDF_MIN_BYTES`; its text is
    :func:`~paperz.devtools.mock_grobid.synthetic_document` for the URL seed, with the same
    reference keys the mock GROBID's synthetic TEI cites, so the PDF's text layer and the parsed
    chunks (text and page ranges) agree line by line.
    """
    items = synthetic_reference_items(url)
    ref_keys = [f"b{i}" for i in range(min(8, len(items)))]
    document = synthetic_document(url, ref_keys=ref_keys)
    return _render_synthetic_pdf(document, url)


def generated_pdf_bytes(url: str, *, synthetic: bool, tei_index: dict[str, Any]) -> bytes:
    """The bytes served for one PDF-shaped request to ``url``.

    Recorded-fixture PDFs keep their exact legacy bytes (their sha256 is in ``tei_index``, which
    is how the mock GROBID finds their recorded TEI) — the recorded fixtures path is untouched.
    In synthetic mode every other URL gets the multi-page :func:`make_synthetic_pdf`; outside
    synthetic mode unknown URLs get the legacy one-page :func:`make_mock_pdf`.
    """
    legacy = make_mock_pdf(url)
    if sha256_hex(legacy) in tei_index:
        return legacy
    if synthetic:
        return make_synthetic_pdf(url)
    return legacy


# --- synthetic mode (opt-in via --synthetic) -------------------------------------

SYNTHETIC_DOI_PREFIX = "10.9999/pz-"
SYNTHETIC_BIORXIV_DOI_PREFIX = "10.1101/pz-"
#: The DOI prefix the synthetic world answers on DataCite (unknown DOIs get a 404 there, like
#: the live API).
SYNTHETIC_DATACITE_DOI_PREFIX = "10.9999/pz-dc-"

S2_HOST = "api.semanticscholar.org"
CROSSREF_HOST = "api.crossref.org"
ARXIV_HOST = "export.arxiv.org"
BIORXIV_HOST = "api.biorxiv.org"
EUTILS_HOST = "eutils.ncbi.nlm.nih.gov"
EUROPEPMC_HOST = "www.ebi.ac.uk"
UNPAYWALL_HOST = "api.unpaywall.org"
DATACITE_HOST = "api.datacite.org"

S2_GRAPH_PREFIX = "/graph/v1/paper/"

_VENUES = (
    "Journal of Mock Results",
    "Transactions on Synthetic Intelligence",
    "Advances in Imaginary Computing",
    "Mock Conference on Learning",
)
_FIRST_NAMES = ("Ada", "Grace", "Alan", "Edsger", "Barbara", "Donald", "Radia", "Linus")
_FAMILY_NAMES = ("Venn", "Hopper", "Turing", "Dijkstra", "Liskov", "Knuth", "Perlman", "Torvalds")


def synthetic_is_oa(canonical_id: str) -> bool:
    """Deterministic open-access decision for one canonical identifier: ~70% OA, ~30% paywalled,
    so synthetic libraries see both PDF-found and ``needs_pdf`` papers."""
    return _synth_int(f"oa:{canonical_id}") % 10 < 7


def _synthetic_s2_id(seed: str) -> str:
    """A stable 40-hex S2 paper id derived from ``seed``."""
    digest = _synth_hash(f"s2id:{seed}")
    return (digest + digest)[:40]


def _synthetic_author_names(seed: str) -> list[str]:
    h = _synth_int(seed)
    return [
        f"{_FIRST_NAMES[(h >> (i * 3)) % len(_FIRST_NAMES)]} "
        f"{_FAMILY_NAMES[(h >> (i * 3 + 1)) % len(_FAMILY_NAMES)]}"
        for i in range(2 + h % 2)
    ]


def _synthetic_venue(seed: str) -> str:
    return _VENUES[_synth_int(seed) % len(_VENUES)]


def _synthetic_abstract(seed: str) -> str:
    return (
        "This synthetic abstract exists only inside the paperz mock-sources service. "
        f"It describes {_synth_hash(seed)[:8]} with enough words to look like an abstract "
        "and to stay unique per identifier."
    )


def _synthetic_date(seed: str) -> str:
    h = _synth_int(seed)
    return f"{_synthetic_year(seed)}-{(h % 12) + 1:02d}-{((h >> 8) % 28) + 1:02d}"


def _synthetic_pdf_url(seed: str) -> str:
    """A PDF-shaped OA URL; the generated-PDF route above serves the bytes."""
    return f"https://oa-mirror.example.org/pdf/{_synth_hash(seed)[:16]}.pdf"


def synthetic_s2_paper(paper_id: str) -> dict[str, Any]:
    """The S2 Graph API paper object for ``paper_id`` (``DOI:...``, ``arXiv:...``, ``PMID:...``,
    ``PMC:...`` or a bare S2 id), derived deterministically from the identifier."""
    kind, sep, value = paper_id.partition(":")
    if not sep:
        kind, value = "S2", paper_id
    external: dict[str, Any] = {}
    if kind == "DOI":
        external["DOI"] = value.lower()
    elif kind == "arXiv":
        external["ArXiv"] = value
    elif kind == "PMID":
        external["PubMed"] = value
    elif kind == "PMC":
        external["PubMedCentral"] = value.removeprefix("PMC")
    else:
        external["CorpusId"] = _synth_int(paper_id)
    oa = synthetic_is_oa(value)
    s2_id = _synthetic_s2_id(paper_id)
    return {
        "paperId": s2_id,
        "title": _synthetic_title(paper_id),
        "authors": [
            {"name": name, "authorId": str(_synth_int(paper_id + "#" + name) % 10**9)}
            for name in _synthetic_author_names(paper_id)
        ],
        "year": _synthetic_year(paper_id),
        "venue": _synthetic_venue(paper_id),
        "abstract": _synthetic_abstract(paper_id),
        "externalIds": external,
        "url": f"https://www.semanticscholar.org/paper/{s2_id}",
        "publicationDate": _synthetic_date(paper_id),
        "referenceCount": 3 + _synth_int(paper_id) % 3,
        "openAccessPdf": (
            {"url": _synthetic_pdf_url(paper_id), "status": "GREEN", "license": "cc-by"}
            if oa
            else {"url": "", "status": "CLOSED"}
        ),
    }


def synthetic_s2_search_match(query: str) -> dict[str, Any]:
    """A synthetic S2 ``/paper/search/match`` answer for ``query``: one paper whose title is the
    query itself (a match endpoint returns the best match for the query), with deterministic
    synthetic authors/year/ids derived from the query hash — so a raw reference that a real S2
    would resolve resolves in the mock too."""
    seed = f"search:{' '.join(query.split()).lower()}"
    s2_id = _synthetic_s2_id(seed)
    doi = SYNTHETIC_DOI_PREFIX + _synth_hash(seed)[:12]
    return {
        "paperId": s2_id,
        "title": query.strip(),
        "authors": [
            {"name": name, "authorId": str(_synth_int(seed + "#" + name) % 10**9)}
            for name in _synthetic_author_names(seed)
        ],
        "year": _synthetic_year(seed),
        "venue": _synthetic_venue(seed),
        "abstract": _synthetic_abstract(seed),
        "externalIds": {"DOI": doi, "CorpusId": _synth_int(seed)},
        "url": f"https://www.semanticscholar.org/paper/{s2_id}",
        "publicationDate": _synthetic_date(seed),
        "referenceCount": 3 + _synth_int(seed) % 3,
        "openAccessPdf": (
            {"url": _synthetic_pdf_url(seed), "status": "GREEN", "license": "cc-by"}
            if synthetic_is_oa(doi)
            else {"url": "", "status": "CLOSED"}
        ),
    }


def synthetic_reference_papers(parent_id: str) -> list[dict[str, Any]]:
    """The bare cited-paper objects for ``parent_id``'s reference list — the shape S2 uses when
    references are embedded in a paper/batch response (``references.*`` fields), i.e. without
    the ``citedPaper`` wrapper and without contexts/intents."""
    return [item["citedPaper"] for item in synthetic_reference_items(parent_id)]


def synthetic_reference_items(parent_id: str) -> list[dict[str, Any]]:
    """The S2 ``/references`` ``data`` items for ``parent_id``: 3-5 references with resolvable
    ids (mostly DOIs, some PubMed-only, some bioRxiv DOIs), at least one of them paywalled so a
    ``needs_pdf`` paper always appears among a library paper's references."""
    count = 3 + _synth_int(parent_id) % 3
    items: list[dict[str, Any]] = []
    saw_paywalled = False
    for i in range(count):
        rseed = f"{parent_id}#ref{i}"
        rhash = _synth_hash(rseed)
        kind = i % 4
        if kind == 3:
            external: dict[str, Any] = {"PubMed": str(90_000_000 + _synth_int(rseed) % 9_999_999)}
        elif kind == 2:
            external = {"DOI": SYNTHETIC_BIORXIV_DOI_PREFIX + rhash[:12]}
        else:
            external = {"DOI": SYNTHETIC_DOI_PREFIX + rhash[:12]}
        doi = external.get("DOI")
        if isinstance(doi, str):
            saw_paywalled = saw_paywalled or not synthetic_is_oa(doi)
        items.append(
            {
                "citedPaper": {
                    "paperId": _synthetic_s2_id(rseed),
                    "title": _synthetic_title(rseed),
                    "authors": [{"name": name} for name in _synthetic_author_names(rseed)],
                    "year": _synthetic_year(rseed),
                    "venue": _synthetic_venue(rseed),
                    "externalIds": external,
                },
                "contexts": [f"Synthetic citation context {_synth_hash(rseed)[:8]}."],
                "intents": ["background"],
                "isInfluential": bool(_synth_int(rseed + "#inf") % 2),
            }
        )
    if count >= 3 and not saw_paywalled:
        # Scan for a deterministically paywalled DOI and make the last reference use it.
        j = 0
        while synthetic_is_oa(SYNTHETIC_DOI_PREFIX + _synth_hash(f"{parent_id}#pw{j}")[:12]):
            j += 1
        paywalled = SYNTHETIC_DOI_PREFIX + _synth_hash(f"{parent_id}#pw{j}")[:12]
        items[-1]["citedPaper"]["externalIds"] = {"DOI": paywalled}
    return items


def synthetic_crossref_work(doi: str) -> dict[str, Any]:
    """A Crossref ``/works/{doi}`` ``message`` object (no PDF links: S2/Unpaywall own those)."""
    seed = f"crossref:{doi}"
    names = _synthetic_author_names(seed)
    return {
        "DOI": doi.lower(),
        "title": [_synthetic_title(seed)],
        "author": [
            {"given": name.split()[0], "family": name.split()[-1], "sequence": "first"}
            for name in names
        ],
        "issued": {
            "date-parts": [
                [_synthetic_year(seed), 1 + _synth_int(seed) % 12, 1 + _synth_int(seed + "d") % 28]
            ]
        },
        "container-title": [_synthetic_venue(seed)],
        "type": "journal-article",
        "reference": [],
        "link": [],
        "license": [],
    }


def synthetic_crossref_pii_item(pii: str) -> dict[str, Any]:
    """The single Crossref ``/works`` item a ``filter=alternative-id:<PII>`` lookup gets in
    synthetic mode: a deterministic synthetic work whose DOI derives from the PII,
    carrying the PII as its ``alternative-id`` — exactly one item, so the caller's
    unambiguity rule accepts it."""
    doi = SYNTHETIC_DOI_PREFIX + "pii-" + _synth_hash(f"pii:{pii}")[:12]
    work = synthetic_crossref_work(doi)
    work["alternative-id"] = [pii]
    return work


def synthetic_datacite_record(doi: str) -> dict[str, Any]:
    """A DataCite ``GET /dois/{doi}`` JSON:API envelope for a synthetic DOI (only DOIs under
    :data:`SYNTHETIC_DATACITE_DOI_PREFIX` get one; every other DOI 404s, like the live API)."""
    seed = f"datacite:{doi}"
    names = _synthetic_author_names(seed)
    creators = [
        {
            "name": name,
            "givenName": name.split()[0],
            "familyName": name.split()[-1],
            "nameType": "Personal",
        }
        for name in names
    ]
    creators.append({"name": "Mock Synthetic Repository", "nameType": "Organizational"})
    issued = _synthetic_date(seed)
    references = [
        {
            "relatedIdentifier": SYNTHETIC_DOI_PREFIX + _synth_hash(f"{seed}#ref{i}")[:12],
            "relatedIdentifierType": "DOI",
            "relationType": "References",
        }
        for i in range(2)
    ]
    return {
        "data": {
            "id": doi.lower(),
            "type": "dois",
            "attributes": {
                "doi": doi.lower(),
                "titles": [{"title": _synthetic_title(seed)}],
                "creators": creators,
                "publisher": "Mock Synthetic Repository",
                "container": {"title": _synthetic_venue(seed)},
                "publicationYear": _synthetic_year(seed),
                "dates": [{"date": issued, "dateType": "Issued"}],
                "descriptions": [
                    {"description": _synthetic_abstract(seed), "descriptionType": "Abstract"}
                ],
                "url": f"https://repo.example.org/abs/{_synth_hash(seed)[:12]}",
                "relatedIdentifiers": references,
            },
        }
    }


def synthetic_unpaywall(doi: str) -> dict[str, Any]:
    """An Unpaywall ``/v2/{doi}`` record; OA status agrees with :func:`synthetic_is_oa` so S2 and
    Unpaywall never disagree about the same DOI."""
    seed = f"unpaywall:{doi}"
    oa = synthetic_is_oa(doi)
    record: dict[str, Any] = {
        "doi": doi.lower(),
        "is_oa": oa,
        "title": _synthetic_title(seed),
        "journal_name": _synthetic_venue(seed),
        "published_date": _synthetic_date(seed),
        "z_authors": [{"raw_author_name": name} for name in _synthetic_author_names(seed)],
        "doi_url": f"https://doi.org/{doi.lower()}",
        "best_oa_location": None,
        "oa_locations": [],
    }
    if oa:
        best = {
            "url_for_pdf": f"https://cdn.unpaywall.example.org/pdf/{_synth_hash(doi)[:16]}.pdf",
            "url": f"https://cdn.unpaywall.example.org/articles/{_synth_hash(doi)[:16]}",
            "license": "cc-by",
            "version": "publishedVersion",
            "host_type": "publisher",
        }
        record["best_oa_location"] = best
        record["oa_locations"] = [best]
    return record


def _xml_escape(text: str) -> str:
    return (
        text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )


def synthetic_arxiv_feed(id_list: list[str]) -> str:
    """An arXiv Atom API feed with one entry per requested id (never empty: synthetic mode knows
    every id), including the ``application/pdf`` link the client turns into a PDF candidate."""
    entries = []
    for arxiv_id in id_list:
        seed = f"arxiv:{arxiv_id}"
        published = _synthetic_date(seed)
        authors = "".join(
            f"<author><name>{_xml_escape(name)}</name></author>"
            for name in _synthetic_author_names(seed)
        )
        arxiv_doi = SYNTHETIC_DOI_PREFIX + _synth_hash(seed)[:12]
        entries.append(
            f"""  <entry>
    <id>http://arxiv.org/abs/{_xml_escape(arxiv_id)}</id>
    <updated>{published}T00:00:00Z</updated>
    <published>{published}T00:00:00Z</published>
    <title>{_xml_escape(_synthetic_title(seed))}</title>
    <summary>{_xml_escape(_synthetic_abstract(seed))}</summary>
    {authors}
    <link href="http://arxiv.org/abs/{_xml_escape(arxiv_id)}" rel="alternate" type="text/html"/>
    <link title="pdf" href="https://arxiv.org/pdf/{_xml_escape(arxiv_id)}" rel="related"
          type="application/pdf"/>
    <arxiv:doi xmlns:arxiv="http://arxiv.org/schemas/atom">{_xml_escape(arxiv_doi)}</arxiv:doi>
  </entry>"""
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">\n'
        f"{''.join(entries)}\n</feed>\n"
    )


def synthetic_biorxiv_details(server: str, doi: str) -> dict[str, Any]:
    """A bioRxiv/medRxiv ``/details/{server}/{doi}`` collection with one version."""
    seed = f"biorxiv:{doi}"
    authors = "; ".join(
        f"{name.split()[-1]}, {' '.join(reversed(name.split()[:-1]))}"
        for name in _synthetic_author_names(seed)
    )
    return {
        "collection": [
            {
                "version": "1",
                "date": _synthetic_date(seed),
                "title": _synthetic_title(seed),
                "authors": authors,
                "abstract": _synthetic_abstract(seed),
                "published": "",
            }
        ]
    }


def synthetic_esummary(db: str, ids: list[str]) -> dict[str, Any]:
    """An NCBI ``esummary.fcgi`` result for ``db`` (``pubmed`` or ``pmc``) and ``ids``."""
    result: dict[str, Any] = {"uids": ids}
    for uid in ids:
        seed = f"esummary:{db}:{uid}"
        article_ids = [{"idtype": "pmc" if db == "pmc" else "pubmed", "value": uid}]
        record: dict[str, Any] = {
            "title": _synthetic_title(seed),
            "journal_title": _synthetic_venue(seed),
            "fulljournalname": f"Full {_synthetic_venue(seed)}",
            "pubdate": f"{_synthetic_year(seed)} Mar 5",
            "authors": [{"name": name} for name in _synthetic_author_names(seed)],
            "volume": str(1 + _synth_int(seed + "#vol") % 200),
            "pages": f"{1 + _synth_int(seed + '#pg') % 500}-{9 + _synth_int(seed + '#pg2') % 500}",
            "articleids": article_ids,
        }
        if db == "pubmed":
            record["source"] = _synthetic_venue(seed)
        if uid == DEMO_KEY_PMID:
            # R3: the demo title-less reference's ECitMatch hit — a record that passes the
            # acceptance rule (surname, year, volume, pages, journal + ISO abbreviation).
            record.update(
                {
                    "title": _synthetic_title(f"esummary:pubmed:{DEMO_KEY_PMID}#title"),
                    "source": "J Mock Physiol",
                    "fulljournalname": DEMO_KEY_VENUE,
                    "pubdate": f"{DEMO_KEY_YEAR} Mar 5",
                    "authors": [
                        {"name": f"{name.split()[-1]} {name.split()[0][0]}"}
                        for name in DEMO_KEY_AUTHORS
                    ],
                    "volume": DEMO_KEY_VOLUME,
                    "pages": f"{DEMO_KEY_FIRST_PAGE}-{DEMO_KEY_LAST_PAGE}",
                }
            )
        result[uid] = record
    return {"result": result}


def synthetic_ecitmatch(bdata: str) -> str:
    """An NCBI ``ecitmatch.cgi`` answer for the ``bdata`` citation lines: one output line per
    input line (the input echoed with the PMID appended in the rightmost field), ``NOT_FOUND``
    for every miss — plus the one synthetic hit: the R3 demo title-less reference, answered
    with :data:`~paperz.devtools.mock_grobid.DEMO_KEY_PMID`."""
    from paperz.sources.pubmed import journal_for_ecitmatch

    out: list[str] = []
    for line in bdata.splitlines():
        if not line.strip():
            continue
        parts = line.split("|")
        journal = parts[0].strip().lower() if len(parts) > 0 else ""
        year = parts[1].strip() if len(parts) > 1 else ""
        volume = parts[2].strip() if len(parts) > 2 else ""
        first_page = parts[3].strip() if len(parts) > 3 else ""
        author = parts[4].strip().lower() if len(parts) > 4 else ""
        answer = "NOT_FOUND"
        if (
            journal == journal_for_ecitmatch(DEMO_KEY_VENUE).lower()
            and year == str(DEMO_KEY_YEAR)
            and volume == DEMO_KEY_VOLUME
            and first_page == DEMO_KEY_FIRST_PAGE
            and author == DEMO_KEY_AUTHORS[0].split()[-1].lower()
        ):
            answer = DEMO_KEY_PMID
        out.append(f"{line}{answer}")
    return "\n".join(out) + ("\n" if out else "")


def synthetic_efetch(pmid: str) -> str:
    """An NCBI ``efetch.fcgi`` PubMed XML record (abstract, no reference list — S2 owns those)."""
    seed = f"efetch:{pmid}"
    authors = "".join(
        f"<Author><LastName>{_xml_escape(name.split()[-1])}</LastName>"
        f"<ForeName>{_xml_escape(name.split()[0])}</ForeName></Author>"
        for name in _synthetic_author_names(seed)
    )
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation>
      <Article>
        <ArticleTitle>{_xml_escape(_synthetic_title(seed))}</ArticleTitle>
        <Abstract><AbstractText>{_xml_escape(_synthetic_abstract(seed))}</AbstractText></Abstract>
        <Journal><Title>{_xml_escape(_synthetic_venue(seed))}</Title></Journal>
        <AuthorList>{authors}</AuthorList>
      </Article>
      <PMID>{_xml_escape(pmid)}</PMID>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">{_xml_escape(pmid)}</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


def synthetic_europepmc_search(query: str) -> dict[str, Any]:
    """An Europe PMC ``/search`` result for a PMC id query: open access with a PDF render URL
    when the id hashes to OA, closed otherwise."""
    pmcid = query if query.upper().startswith("PMC") else f"PMC{query}"
    oa = synthetic_is_oa(pmcid)
    record: dict[str, Any] = {
        "pmcid": pmcid,
        "isOpenAccess": "Y" if oa else "N",
        "fullTextUrlList": {"fullTextUrl": []},
    }
    if oa:
        record["fullTextUrlList"]["fullTextUrl"] = [
            {
                "documentStyle": "pdf",
                "site": "Europe_PMC",
                "url": f"https://www.ebi.ac.uk/europepmc/articles/{pmcid}?pdf=render",
                "availability": "Open access",
            }
        ]
    return {"resultList": {"result": [record]}}


def synthetic_landing_page(url: str) -> str:
    """A publisher-style landing page for an unknown URL, carrying a ``citation_doi`` meta tag
    that :func:`paperz.pipeline.resolve_url.resolve_unresolved_url` reads."""
    doi = SYNTHETIC_DOI_PREFIX + "landing-" + _synth_hash(url)[:10]
    return f"""<!DOCTYPE html>
<html><head>
<meta name="citation_doi" content="{_xml_escape(doi)}">
<title>{_xml_escape(_synthetic_title("landing:" + url))}</title>
</head><body><h1>Synthetic landing page</h1><p>{_xml_escape(url)}</p></body></html>
"""


async def _synthetic_s2_batch(
    request: Request,
    s2_paper_fixtures: dict[str, Any],
    s2_refs_fixtures: dict[str, list[dict[str, Any]]],
) -> Response:
    """``POST /paper/batch`` in synthetic mode: one result per requested id, from the recorded
    single-paper fixture when one exists for that id (fixtures win), else synthetic. When the
    ``fields`` query requests ``references.*`` sub-fields, each paper object also carries its
    reference list embedded (bare paper objects), derived from the recorded ``/references``
    fixture for that id when one exists, else from the synthetic generator. The recorded
    POST-batch fixture cannot be matched per-body, so it is bypassed in synthetic mode; the
    per-id reconstruction reproduces it exactly when the requested body matches."""
    try:
        body = json.loads(await request.body())
    except ValueError:
        return JSONResponse(status_code=400, content={"error": "malformed batch body"})
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list):
        return JSONResponse(status_code=400, content={"error": "batch body must carry an ids list"})
    fields = request.query_params.get("fields", "")
    wants_refs = any(
        field.strip() == "references" or field.strip().startswith("references.")
        for field in fields.split(",")
    )
    results: list[Any] = []
    for paper_id in ids:
        if not isinstance(paper_id, str):
            results.append(None)
            continue
        path = f"{S2_GRAPH_PREFIX}{paper_id}"
        recorded = s2_paper_fixtures.get(path)
        if recorded is not None:
            obj = dict(recorded)
            if wants_refs and "references" not in obj:
                recorded_refs = s2_refs_fixtures.get(path)
                obj["references"] = (
                    recorded_refs
                    if recorded_refs is not None
                    else synthetic_reference_papers(paper_id)
                )
            results.append(obj)
        else:
            obj = synthetic_s2_paper(paper_id)
            if wants_refs:
                obj["references"] = synthetic_reference_papers(paper_id)
            results.append(obj)
    return JSONResponse(results)


async def synthetic_dispatch(
    request: Request,
    host: str,
    path: str,
    query: str,
) -> Response | None:
    """Answer one otherwise-unknown request from the synthetic generators, or return ``None``
    for hosts the generators do not know (the S2 batch endpoint, PDF-shaped URLs and landing
    pages are handled by the caller). Only ever called in synthetic mode, after the fixture
    index missed."""
    method = request.method
    params = dict(parse_qsl(query, keep_blank_values=True))
    if host == S2_HOST:
        if method == "GET":
            # The title-search match endpoint: unknown in non-synthetic mode (a 404 there is
            # exactly S2's "no match" answer), and recorded fixtures win via the caller's
            # fixture index.
            if path == f"{S2_GRAPH_PREFIX}search/match":
                match = synthetic_s2_search_match(params.get("query", ""))
                return JSONResponse({"data": [{**match, "matchScore": 100.0}]})
            references = re.fullmatch(r"/graph/v1/paper/(.+)/references", path)
            if references is not None:
                parent = references.group(1)
                try:
                    limit = int(params.get("limit", "100"))
                    offset = int(params.get("offset", "0"))
                except ValueError:
                    return JSONResponse(status_code=400, content={"error": "bad pagination"})
                items = synthetic_reference_items(parent)
                return JSONResponse({"data": items[offset : offset + limit]})
            paper = re.fullmatch(r"/graph/v1/paper/(.+)", path)
            if paper is not None:
                return JSONResponse(synthetic_s2_paper(paper.group(1)))
    elif host == CROSSREF_HOST and path == "/works":
        filter_param = params.get("filter", "")
        if filter_param.startswith("alternative-id:"):
            # An Elsevier PII lookup (resolve_url resolves cell.com/sciencedirect.com PII
            # URLs through this filter). Exactly one synthetic work, keyed on the PII.
            pii = filter_param.split(":", 1)[1]
            return JSONResponse(
                {
                    "status": "ok",
                    "message": {
                        "items": [synthetic_crossref_pii_item(pii)],
                        "total-results": 1,
                    },
                }
            )
        # Bibliographic (title) search: the mock knows no title matches.
        return JSONResponse({"status": "ok", "message": {"items": [], "total-results": 0}})
    elif host == CROSSREF_HOST and path.startswith("/works/"):
        doi = unquote(path[len("/works/") :])
        return JSONResponse({"status": "ok", "message": synthetic_crossref_work(doi)})
    elif host == ARXIV_HOST and path == "/api/query":
        ids = [part for part in params.get("id_list", "").split(",") if part]
        return Response(content=synthetic_arxiv_feed(ids), media_type="application/atom+xml")
    elif host == BIORXIV_HOST and path.startswith("/details/"):
        server, _, doi = path[len("/details/") :].partition("/")
        return JSONResponse(synthetic_biorxiv_details(server, unquote(doi)))
    elif host == EUTILS_HOST and path.endswith("esummary.fcgi"):
        ids = [part for part in params.get("id", "").split(",") if part]
        return JSONResponse(synthetic_esummary(params.get("db", "pubmed"), ids))
    elif host == EUTILS_HOST and path.endswith("ecitmatch.cgi"):
        # R3: the citation-key match (NOT_FOUND by default, one synthetic hit — see
        # synthetic_ecitmatch).
        return Response(
            content=synthetic_ecitmatch(params.get("bdata", "")),
            media_type="application/xml",
        )
    elif host == EUTILS_HOST and path.endswith("efetch.fcgi"):
        ids = [part for part in params.get("id", "").split(",") if part]
        return Response(
            content=synthetic_efetch(ids[0] if ids else ""), media_type="application/xml"
        )
    elif host == EUROPEPMC_HOST and path.endswith("/search"):
        return JSONResponse(synthetic_europepmc_search(params.get("query", "")))
    elif host == UNPAYWALL_HOST and path.startswith("/v2/"):
        return JSONResponse(synthetic_unpaywall(unquote(path[len("/v2/") :])))
    elif host == DATACITE_HOST and path.startswith("/dois/"):
        doi = unquote(path[len("/dois/") :])
        if doi.lower().startswith(SYNTHETIC_DATACITE_DOI_PREFIX):
            return JSONResponse(synthetic_datacite_record(doi))
        # Unknown DOI: the live API's 404 shape.
        return JSONResponse(
            status_code=404,
            content={
                "errors": [
                    {"status": "404", "title": "The resource you are looking for doesn't exist."}
                ]
            },
        )
    return None


class DelayMiddleware:
    """Pure-ASGI middleware adding ``delay_s`` of latency before every HTTP response."""

    def __init__(self, app: ASGIApp, *, delay_s: float = 0.0) -> None:
        self.app = app
        self.delay_s = delay_s

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.delay_s <= 0:
            await self.app(scope, receive, send)
            return

        async def send_with_delay(message: Message) -> None:
            if message["type"] == "http.response.start":
                await asyncio.sleep(self.delay_s)
            await send(message)

        await self.app(scope, receive, send_with_delay)


def create_app(
    fixtures_dir: Path | None = None, *, delay_ms: float = 0.0, synthetic: bool = False
) -> FastAPI:
    """Build the mock-sources ASGI app over the fixtures in ``fixtures_dir``.

    ``delay_ms`` is the slow mode: every response is delayed by that many milliseconds.
    ``synthetic`` (opt-in) additionally answers otherwise-unknown lookups with
    deterministic synthetic papers; recorded fixtures always win.
    """
    index = build_fixture_index(fixtures_dir or DEFAULT_FIXTURES_DIR)
    misses: list[dict[str, Any]] = []
    logger.info("mock sources: %d fixtures loaded", len(index))

    # The recorded GROBID TEI fixtures (tests/fixtures/grobid.manifest.json), served by
    # PDF sha256 at the mock GROBID endpoints.
    tei_index = load_tei_index(fixtures_dir or DEFAULT_FIXTURES_DIR)
    logger.info("mock sources: %d recorded TEI fixtures loaded", len(tei_index))

    def note_miss(miss: dict[str, Any]) -> None:
        misses.append(miss)
        if len(misses) > MAX_MISSES_REMEMBERED:
            del misses[: len(misses) - MAX_MISSES_REMEMBERED]

    # Recorded S2 single-paper GET paths (``/graph/v1/paper/<id>``), used to reproduce S2's
    # ``400 {"error": "No valid paper ids given"}`` for a batch whose every id is unknown:
    # real S2 answers that 400 when none of the batch's ids is known, while unknown ids in a
    # mixed batch come back as null entries. In synthetic mode every id is known by construction.
    s2_paper_paths: set[str] = {
        path
        for (host, method, path, _query) in index
        if host == S2_HOST
        and method == "GET"
        and path.startswith(S2_GRAPH_PREFIX)
        and not path.endswith("/references")
    }

    # Synthetic mode: the recorded S2 single-paper GET fixtures, keyed by path, so the batch
    # endpoint can answer per requested id from them when they exist (fixtures win); likewise
    # the recorded /references fixtures become the embedded reference lists (bare paper objects)
    # that a batch request with references.* fields must carry.
    s2_paper_fixtures: dict[str, Any] = {}
    s2_refs_fixtures: dict[str, list[dict[str, Any]]] = {}
    if synthetic:
        for (host, method, path, _query), envelope in index.items():
            if host != S2_HOST or method != "GET" or not path.startswith(S2_GRAPH_PREFIX):
                continue
            if path.endswith("/references"):
                body = json.loads(envelope["response"]["body"])
                data = body.get("data") if isinstance(body, dict) else None
                if isinstance(data, list):
                    s2_refs_fixtures[path[: -len("/references")]] = [
                        item["citedPaper"]
                        for item in data
                        if isinstance(item, dict) and isinstance(item.get("citedPaper"), dict)
                    ]
            else:
                s2_paper_fixtures[path] = json.loads(envelope["response"]["body"])
        logger.info(
            "mock sources: synthetic mode ON (%d S2 paper fixtures reused, "
            "%d with recorded references)",
            len(s2_paper_fixtures),
            len(s2_refs_fixtures),
        )

    app = FastAPI(title="paperz mock sources", docs_url=None, openapi_url=None, redoc_url=None)

    # Mock GROBID (/grobid/api/... and /api/...) and mock LLM (/llm/v1/... etc.), mounted
    # before the catch-all below so their paths win. In synthetic mode the GROBID fallback
    # derives its reference list from the synthetic S2 generator, so the TEI's bibliography
    # matches what the synthetic paper cites.
    attach_grobid_routes(
        app,
        tei_index=tei_index,
        synthetic=synthetic,
        reference_factory=synthetic_reference_items if synthetic else None,
        on_miss=note_miss,
        grobid_version=grobid_version_of(tei_index),
    )
    attach_llm_routes(app)

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "fixtures": len(index),
            "synthetic": synthetic,
            "tei_fixtures": len(tei_index),
            "grobid_mock": True,
            "llm_mock": True,
        }

    @app.get("/misses")
    async def get_misses() -> list[dict[str, Any]]:
        """Requests no fixture covered (and not PDF-shaped or synthetic), most recent last."""
        return list(misses)

    @app.delete("/misses")
    async def clear_misses() -> dict[str, Any]:
        misses.clear()
        return {"cleared": True}

    @app.api_route("/{full_path:path}", methods=HTTP_METHODS, include_in_schema=False)
    async def serve(request: Request) -> Response:
        # raw_path keeps the original percent-encoding (e.g. %2F in Crossref DOIs); some ASGI
        # servers include the query string in it, so split it off either way.
        raw = request.scope.get("raw_path", b"").decode("ascii")
        raw_path, _, raw_query = raw.partition("?")
        query = request.scope.get("query_string", b"").decode("ascii") or raw_query

        path = raw_path[1:] if raw_path.startswith("/") else raw_path
        if path.startswith(MOCK_PREFIX + "/"):
            path = path[len(MOCK_PREFIX) + 1 :]
        host, _, rest = path.partition("/")
        original_path = "/" + rest
        key = fixture_key(host, request.method, original_path, query)

        # In synthetic mode the S2 batch endpoint is answered per requested id (the recorded
        # POST-batch fixture matches any body, so it cannot be used as-is), with embedded
        # references when the fields ask for references.*.
        if (
            synthetic
            and host == S2_HOST
            and request.method == "POST"
            and original_path == f"{S2_GRAPH_PREFIX}batch"
        ):
            return await _synthetic_s2_batch(request, s2_paper_fixtures, s2_refs_fixtures)

        if (
            not synthetic
            and host == S2_HOST
            and request.method == "POST"
            and original_path == f"{S2_GRAPH_PREFIX}batch"
        ):
            # Reproduce S2's all-unknown-batch answer: a POST /paper/batch in which none of
            # the requested ids has a recorded paper fixture gets the same 400 the live API
            # returns — "No valid paper ids given" — instead of the recorded batch fixture.
            try:
                batch_body = json.loads(await request.body())
            except ValueError:
                batch_body = None
            batch_ids = batch_body.get("ids") if isinstance(batch_body, dict) else None
            if isinstance(batch_ids, list) and not any(
                isinstance(i, str) and f"{S2_GRAPH_PREFIX}{i}" in s2_paper_paths for i in batch_ids
            ):
                logger.info(
                    "mock sources: S2 batch of %d all-unknown ids -> 400 No valid paper ids given",
                    len(batch_ids),
                )
                return JSONResponse(status_code=400, content={"error": "No valid paper ids given"})

        envelope = index.get(key)
        if envelope is not None:
            recorded = envelope["response"]
            headers = (
                {"content-type": recorded["content_type"]} if recorded.get("content_type") else {}
            )
            return Response(
                content=recorded["body"].encode("utf-8"),
                status_code=int(recorded["status"]),
                headers=headers,
            )

        if synthetic:
            response = await synthetic_dispatch(request, host, original_path, query)
            if response is not None:
                logger.info(
                    "mock sources: synthetic answer for %s %s%s%s",
                    request.method,
                    host,
                    original_path,
                    f"?{query}" if query else "",
                )
                return response

        if looks_like_pdf(original_path, query):
            # In synthetic mode, a Europe PMC render URL only serves a PDF when the article is
            # deterministically open access — the provider builds this URL from the PMCID alone,
            # so the OA decision must stay consistent with the search API's answer.
            if (
                synthetic
                and host == EUROPEPMC_HOST
                and original_path.startswith("/europepmc/articles/")
            ):
                pmcid = original_path.rsplit("/", 1)[-1]
                if not synthetic_is_oa(pmcid):
                    return JSONResponse(status_code=404, content={"error": "not open access"})
            url = f"https://{host}{original_path}" + (f"?{query}" if query else "")
            # Recorded-fixture PDFs keep their legacy bytes (their sha256 is in the TEI index);
            # in synthetic mode the rest get the realistic multi-page synthetic PDF that
            # matches the synthetic TEI.
            pdf_bytes = generated_pdf_bytes(url, synthetic=synthetic, tei_index=tei_index)
            logger.info("mock sources: generated PDF for %s (%d bytes)", url, len(pdf_bytes))
            return Response(content=pdf_bytes, media_type="application/pdf")

        if synthetic and request.method == "GET":
            # Any other unknown page (a pasted publisher URL): a landing page whose
            # citation_doi meta tag resolve_url can read.
            url = f"https://{host}{original_path}" + (f"?{query}" if query else "")
            logger.info("mock sources: synthetic landing page for %s", url)
            return Response(content=synthetic_landing_page(url), media_type="text/html")

        miss = {
            "method": request.method,
            "host": host,
            "path": original_path,
            "query": scrub_params(query),
        }
        note_miss(miss)
        logger.warning(
            "MOCK MISS (no fixture): %s %s%s%s -> 404; record it with "
            "`python -m paperz.devtools.record_fixtures`",
            request.method,
            host,
            original_path,
            f"?{query}" if query else "",
        )
        return JSONResponse(status_code=404, content={"error": "no fixture", **miss})

    if delay_ms > 0:
        app.add_middleware(DelayMiddleware, delay_s=delay_ms / 1000.0)
    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0", help="bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"default: {DEFAULT_PORT}")
    parser.add_argument(
        "--delay-ms",
        type=float,
        default=0.0,
        help="slow mode: delay every response by this many milliseconds",
    )
    parser.add_argument(
        "--fixtures",
        type=Path,
        default=DEFAULT_FIXTURES_DIR,
        help="fixture directory (default: backend/tests/fixtures)",
    )
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="T12b opt-in: answer otherwise-unknown lookups with deterministic synthetic "
        "papers (recorded fixtures always win)",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    app = create_app(args.fixtures, delay_ms=args.delay_ms, synthetic=args.synthetic)
    logger.info(
        "serving mock sources on http://%s:%d (delay %.0f ms, synthetic %s)",
        args.host,
        args.port,
        args.delay_ms,
        "on" if args.synthetic else "off",
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
