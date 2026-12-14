"""Tests for the mock GROBID endpoint (:mod:`paperz.devtools.mock_grobid`).

The TEI-by-sha256 lookup is exercised against the real recorded fixtures
(``tests/fixtures/grobid.manifest.json`` and, in the private repository,
``tests/fixtures_private/grobid.manifest.json``) and against a throwaway fixtures dir; the
synthetic fallback is checked by parsing its TEI with :func:`paperz.parsing.tei.parse_tei`; the
routes are exercised in-process through ``httpx.ASGITransport``, including one end-to-end run of
the production :class:`~paperz.parsing.client.GrobidHttpClient` against the mock — no running
GROBID, no network.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import SectionKind
from paperz.devtools.mock_grobid import (
    DEFAULT_GROBID_VERSION,
    attach_grobid_routes,
    grobid_version_of,
    load_tei_index,
    synthetic_tei,
)
from paperz.devtools.mock_sources import (
    DEFAULT_FIXTURES_DIR,
    create_app,
    make_mock_pdf,
    make_synthetic_pdf,
    synthetic_reference_items,
)
from paperz.parsing.client import GrobidHttpClient
from paperz.parsing.tei import parse_tei
from tests.fixture_support import PRIVATE_FIXTURES_DIR

# A pdf sha256 recorded in tests/fixtures_private/grobid.manifest.json (arXiv:1706.03762 —
# private: the arXiv licence grants no redistribution right).
ATTENTION_PDF_SHA = "bdfaa68d8984f0dc02beaca527b76f207d99b666d31d1da728ee0728182df697"

PUBLIC_MANIFEST = json.loads((DEFAULT_FIXTURES_DIR / "grobid.manifest.json").read_text())
PRIVATE_MANIFEST_PATH = PRIVATE_FIXTURES_DIR / "grobid.manifest.json"
PRIVATE_MANIFEST: dict[str, Any] = {"fixtures": {}}
if PRIVATE_MANIFEST_PATH.is_file():
    PRIVATE_MANIFEST = json.loads(PRIVATE_MANIFEST_PATH.read_text())

RECORDED_SHA_PARAMS = [
    pytest.param(str(meta["pdf_sha256"]), id=f"public:{meta['pdf_sha256'][:8]}")
    for meta in sorted(PUBLIC_MANIFEST["fixtures"].values(), key=lambda m: str(m["pdf_sha256"]))
]
PRIVATE_SHAS = {str(meta["pdf_sha256"]) for meta in PRIVATE_MANIFEST.get("fixtures", {}).values()}
RECORDED_SHA_PARAMS += [
    pytest.param(sha, id=f"private:{sha[:8]}", marks=pytest.mark.private_fixtures)
    for sha in sorted(PRIVATE_SHAS)
]


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mock.test")


async def _post_pdf(client: httpx.AsyncClient, path: str, pdf: bytes) -> httpx.Response:
    return await client.post(
        path,
        files={"input": ("paper.pdf", pdf, "application/pdf")},
        data={
            "consolidateHeader": "0",
            "consolidateCitations": "0",
            "segmentSentences": "1",
            "teiCoordinates": ["s", "ref", "head"],
        },
    )


# --- the TEI fixture index -------------------------------------------------------------


def test_load_tei_index_reads_the_recorded_manifest() -> None:
    index = load_tei_index(DEFAULT_FIXTURES_DIR)
    # every recorded public fixture has its pdf_sha256
    assert len(index) == len(PUBLIC_MANIFEST["fixtures"])
    for sha, entry in index.items():
        assert sha == sha.lower() and len(sha) == 64
        assert entry.tei.lstrip().startswith("<?xml")
        doc = parse_tei(entry.tei)
        assert doc.references, f"fixture {sha[:8]} parsed to no references"
    assert grobid_version_of(index) == DEFAULT_GROBID_VERSION


@pytest.mark.private_fixtures
def test_load_tei_index_reads_the_private_manifest() -> None:
    """The recordings that cannot be redistributed keep working in the private repository."""
    index = load_tei_index(PRIVATE_FIXTURES_DIR)
    assert len(index) == len(PRIVATE_MANIFEST["fixtures"]) == 3
    assert ATTENTION_PDF_SHA in index
    for entry in index.values():
        assert entry.tei.lstrip().startswith("<?xml")
        assert parse_tei(entry.tei).references
    assert grobid_version_of(index) == DEFAULT_GROBID_VERSION


def test_load_tei_index_missing_manifest_is_empty(tmp_path: Path) -> None:
    assert load_tei_index(tmp_path) == {}


# --- the synthetic TEI fallback ----------------------------------------------------------


def test_synthetic_tei_is_deterministic_and_parses_non_trivially() -> None:
    pdf = make_mock_pdf("https://oa-mirror.example.org/pdf/deadbeef.pdf")
    tei = synthetic_tei(pdf)
    assert tei == synthetic_tei(pdf)
    doc = parse_tei(tei)
    assert doc.title and "Synthetic mock paper" in doc.title
    assert doc.abstract and len(doc.abstract) > 40
    kinds = {section.kind for section in doc.sections}
    assert {
        SectionKind.ABSTRACT,
        SectionKind.INTRO,
        SectionKind.METHODS,
        SectionKind.RESULTS,
        SectionKind.DISCUSSION,
        SectionKind.DATA_AVAILABILITY,
        SectionKind.CODE_AVAILABILITY,
    } <= kinds
    assert len(doc.references) >= 3
    assert all(ref.doi for ref in doc.references)
    assert len(doc.mentions) >= 3
    known_keys = {ref.key for ref in doc.references}
    for mention in doc.mentions:
        assert mention.reference_key in known_keys
        assert mention.sentence
        assert mention.page is not None
    # A different PDF yields a different document.
    other = parse_tei(synthetic_tei(make_mock_pdf("https://oa-mirror.example.org/pdf/other.pdf")))
    assert other.title != doc.title


def test_synthetic_tei_references_come_from_the_s2_generator() -> None:
    url = "https://oa-mirror.example.org/pdf/abc123.pdf"
    pdf = make_mock_pdf(url)
    tei = synthetic_tei(pdf, reference_factory=synthetic_reference_items)
    doc = parse_tei(tei)
    expected = synthetic_reference_items(url)  # the PDF's seed is its embedded URL
    expected_dois = [
        item["citedPaper"]["externalIds"]["DOI"]
        for item in expected
        if isinstance(item["citedPaper"].get("externalIds", {}).get("DOI"), str)
    ]
    assert [ref.doi for ref in doc.references if ref.doi] == expected_dois


# --- HTTP routes -------------------------------------------------------------------------


async def test_isalive_and_version_on_both_prefixes() -> None:
    app = create_app(synthetic=True)
    async with _client(app) as client:
        for prefix in ("/grobid", ""):
            alive = await client.get(f"{prefix}/api/isalive")
            assert alive.status_code == 200
            assert alive.text == "true"
            version = await client.get(f"{prefix}/api/version")
            assert version.status_code == 200
            assert version.json() == {
                "version": DEFAULT_GROBID_VERSION,
                "revision": DEFAULT_GROBID_VERSION,
            }


async def test_process_fulltext_serves_synthetic_tei_in_synthetic_mode() -> None:
    app = create_app(synthetic=True)
    pdf = make_mock_pdf("https://oa-mirror.example.org/pdf/synth1.pdf")
    async with _client(app) as client:
        for prefix in ("/grobid", ""):
            response = await _post_pdf(client, f"{prefix}/api/processFulltextDocument", pdf)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("application/xml")
            assert response.text == synthetic_tei(pdf, reference_factory=synthetic_reference_items)
            doc = parse_tei(response.text)
            assert len(doc.sections) >= 6 and len(doc.mentions) >= 3


async def test_process_fulltext_rejects_non_pdf_input() -> None:
    app = create_app(synthetic=True)
    async with _client(app) as client:
        response = await client.post(
            "/grobid/api/processFulltextDocument",
            files={"input": ("notes.txt", b"hello world", "text/plain")},
        )
        assert response.status_code == 400
        response = await client.post("/grobid/api/processFulltextDocument", data={"foo": "bar"})
        assert response.status_code == 400


async def test_process_fulltext_serves_recorded_fixture_by_sha(tmp_path: Path) -> None:
    # A throwaway fixtures dir whose manifest maps one known sha256 to one TEI file.
    pdf = make_mock_pdf("https://example.org/pdf/fixture-target.pdf")
    sha = sha256_hex(pdf)
    tei = synthetic_tei(pdf)  # any well-formed TEI; the mock must return it verbatim
    tei_dir = tmp_path / "grobid"
    tei_dir.mkdir()
    (tei_dir / "target.tei.xml").write_text(tei)
    (tmp_path / "grobid.manifest.json").write_text(
        json.dumps(
            {
                "fixtures": {
                    "target": {
                        "file": "target.tei.xml",
                        "pdf_sha256": sha,
                        "grobid_version": "0.9.1",
                    }
                }
            }
        )
    )
    app = create_app(tmp_path, synthetic=False)
    async with _client(app) as client:
        response = await _post_pdf(client, "/grobid/api/processFulltextDocument", pdf)
        assert response.status_code == 200
        assert response.text == tei
        # An unknown PDF outside synthetic mode is a loud miss.
        other = make_mock_pdf("https://example.org/pdf/unknown.pdf")
        miss_response = await _post_pdf(client, "/grobid/api/processFulltextDocument", other)
        assert miss_response.status_code == 404
        assert miss_response.json()["pdf_sha256"] == sha256_hex(other)
        misses = (await client.get("/misses")).json()
        assert any(m.get("pdf_sha256") == sha256_hex(other) for m in misses)


async def test_production_grobid_client_runs_against_the_mock() -> None:
    """The real client (version fetch + multipart POST with the production form fields) works
    against the mock app end to end."""
    app = create_app(synthetic=True)
    pdf = make_mock_pdf("https://oa-mirror.example.org/pdf/client-e2e.pdf")
    async with _client(app) as http:
        client = GrobidHttpClient("http://mock.test/grobid", client=http)
        result = await client.process_fulltext(pdf)
        assert result.grobid_version == DEFAULT_GROBID_VERSION
        doc = parse_tei(result.tei)
        assert doc.title and len(doc.references) >= 3 and len(doc.mentions) >= 3
        # Deterministic: the same PDF parses to the same TEI.
        again = await client.process_fulltext(pdf)
        assert again.tei == result.tei


async def test_routes_can_be_attached_standalone() -> None:
    """attach_grobid_routes works on a bare FastAPI app (no mock_sources fixtures)."""
    app = FastAPI()
    attach_grobid_routes(app, tei_index=load_tei_index(DEFAULT_FIXTURES_DIR), synthetic=False)
    async with _client(app) as client:
        assert (await client.get("/api/isalive")).status_code == 200
        assert (await client.get("/grobid/api/version")).json()["version"] == DEFAULT_GROBID_VERSION


@pytest.mark.parametrize("sha", RECORDED_SHA_PARAMS)
def test_recorded_fixture_shas_parse(sha: str) -> None:
    fixtures_dir = PRIVATE_FIXTURES_DIR if sha in PRIVATE_SHAS else DEFAULT_FIXTURES_DIR
    entry = load_tei_index(fixtures_dir)[sha]
    doc = parse_tei(entry.tei)
    assert doc.title
    assert doc.references and doc.mentions


# --- demo references for the reference-resolution E2E (R1) ---------------------------------


def test_demo_seed_gets_the_three_demo_references() -> None:
    """For one seed in five (deterministic), the synthetic TEI starts with the demo
    references: an arXiv link only, a web reference (GitHub URL + blog title), a title-only
    reference and (R3) a title-less journal reference with volume and pages. The E2E seed paper
    is the OA DOI ``10.9999/paperz-r1-demo-1`` (its PDF URL is the seed)."""
    from paperz.devtools.mock_grobid import (
        DEMO_ARXIV_LINK_TITLE,
        DEMO_ARXIV_URL,
        DEMO_GITHUB_URL,
        DEMO_KEY_AUTHORS,
        DEMO_KEY_FIRST_PAGE,
        DEMO_KEY_LAST_PAGE,
        DEMO_KEY_VENUE,
        DEMO_KEY_VOLUME,
        DEMO_KEY_YEAR,
        DEMO_TITLE_ONLY_TITLE,
        DEMO_WEB_TITLE,
        is_demo_reference_seed,
        synth_hash,
    )
    from paperz.devtools.mock_sources import synthetic_s2_paper

    seed = (
        "https://oa-mirror.example.org/pdf/"
        + synth_hash("DOI:10.9999/paperz-r1-demo-1")[:16]
        + ".pdf"
    )
    assert is_demo_reference_seed(seed)
    # a non-demo seed does not get them
    assert not is_demo_reference_seed("https://oa-mirror.example.org/pdf/deadbeef.pdf")

    pdf = make_synthetic_pdf(seed)
    doc = parse_tei(synthetic_tei(pdf, reference_factory=synthetic_reference_items))
    refs = doc.references
    # the demo references come first, with keys b0..b3
    assert [ref.key for ref in refs[:4]] == ["b0", "b1", "b2", "b3"]
    arxiv_ref, web_ref, title_ref, key_ref = refs[:4]
    # arXiv link only: the URL carries the id, there is no idno — and the mock S2 batch knows the
    # id, with exactly the written title (so the id record does not contradict it)
    assert arxiv_ref.url == DEMO_ARXIV_URL
    assert arxiv_ref.doi is None and arxiv_ref.arxiv_id is None
    assert arxiv_ref.title == DEMO_ARXIV_LINK_TITLE
    assert (
        synthetic_s2_paper(f"arXiv:{arxiv_ref.url.rsplit('/', 1)[-1]}")["title"] == arxiv_ref.title
    )
    # the web reference: a GitHub URL and an engineering-blog title
    assert web_ref.url == DEMO_GITHUB_URL and web_ref.title == DEMO_WEB_TITLE
    # the title-only reference: no link, no id
    assert title_ref.url is None and title_ref.doi is None and title_ref.arxiv_id is None
    assert title_ref.title == DEMO_TITLE_ONLY_TITLE
    # R3: the title-less journal reference with volume and pages (the PNAS-style shape: an empty
    # analytic title, the venue in the monogr, the details in biblScope)
    assert not key_ref.title and key_ref.url is None and key_ref.doi is None
    assert key_ref.authors == DEMO_KEY_AUTHORS and key_ref.year == DEMO_KEY_YEAR
    assert key_ref.venue == DEMO_KEY_VENUE
    assert key_ref.volume == DEMO_KEY_VOLUME
    assert key_ref.first_page == DEMO_KEY_FIRST_PAGE and key_ref.last_page == DEMO_KEY_LAST_PAGE
    # the rest of the bibliography still comes from the S2 generator
    assert refs[4].doi is not None
