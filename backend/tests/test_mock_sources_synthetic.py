"""Tests for the opt-in synthetic mode of the mock-sources service.

Synthetic mode answers otherwise-unknown lookups (S2 paper/batch/references, Crossref, arXiv,
bioRxiv, PubMed/Europe PMC, Unpaywall, publisher landing pages) with deterministic small papers
derived from a hash of the identifier, so the synthetic world over the 6 recorded fixture
papers stays bounded. Recorded fixtures always win. The mode is off by default: without
``--synthetic`` unknown requests still 404 (covered by ``test_mock_sources.py``).
"""

import json
from typing import Any
from urllib.parse import urlsplit

import pytest

from paperz.contracts.sources import Identifier, IdKind
from paperz.core.http import create_http_client
from paperz.core.settings import Settings
from paperz.devtools.mock_sources import (
    DEFAULT_FIXTURES_DIR,
    S2_GRAPH_PREFIX,
    S2_HOST,
    SYNTHETIC_DOI_PREFIX,
    build_fixture_index,
    create_app,
    synthetic_is_oa,
    synthetic_reference_items,
    synthetic_s2_paper,
    synthetic_unpaywall,
)
from tests.fixture_support import Harness
from tests.test_mock_sources import asgi_client, make_clients, mock_server

UNKNOWN_DOI = "10.9999/pz-deadbeefcafe"
PARENT = "DOI:10.9999/pz-parent000"


def _doi_with_oa(oa: bool) -> str:
    """Scan for a synthetic DOI the generator deterministically marks OA / paywalled."""
    j = 0
    while synthetic_is_oa(SYNTHETIC_DOI_PREFIX + f"flag{j}") != oa:
        j += 1
    return SYNTHETIC_DOI_PREFIX + f"flag{j}"


def s2_paper_fixture_url(paper_id: str) -> str:
    """The recorded single-paper GET fixture URL for ``paper_id`` (e.g. ``arXiv:1706.03762``)."""
    for (host, method, path, _query), envelope in build_fixture_index(DEFAULT_FIXTURES_DIR).items():
        if host == S2_HOST and method == "GET" and path == f"{S2_GRAPH_PREFIX}{paper_id}":
            request = envelope["request"]
            parts = urlsplit(request["url"])
            return f"/_/{parts.hostname}{parts.path}?{parts.query}"
    raise AssertionError(f"no S2 paper fixture for {paper_id}")


def s2_paper_fixture_body(paper_id: str) -> Any:
    """The recorded single-paper GET fixture response body for ``paper_id``."""
    for (host, method, path, _q), envelope in build_fixture_index(DEFAULT_FIXTURES_DIR).items():
        if host == S2_HOST and method == "GET" and path == f"{S2_GRAPH_PREFIX}{paper_id}":
            return json.loads(envelope["response"]["body"])
    raise AssertionError(f"no S2 paper fixture for {paper_id}")


def _s2_path(paper_id: str) -> str:
    return f"/_/{S2_HOST}{S2_GRAPH_PREFIX}{paper_id}"


# --- the ASGI app, in-process -------------------------------------------------


async def test_healthz_reports_synthetic_flag() -> None:
    async with asgi_client(create_app(synthetic=True)) as client:
        body = (await client.get("/healthz")).json()
    assert body["synthetic"] is True and body["fixtures"] > 0
    async with asgi_client(create_app()) as client:
        assert (await client.get("/healthz")).json()["synthetic"] is False


async def test_recorded_fixture_wins_over_synthetic() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get(s2_paper_fixture_url("arXiv:1706.03762"))
    assert response.status_code == 200
    assert response.json() == s2_paper_fixture_body("arXiv:1706.03762")


async def test_synthetic_s2_paper_for_unknown_id_is_deterministic() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        first = await client.get(_s2_path(f"DOI:{UNKNOWN_DOI}") + "?fields=title")
        second = await client.get(_s2_path(f"DOI:{UNKNOWN_DOI}") + "?fields=title")
    assert first.status_code == second.status_code == 200
    body = first.json()
    assert body == second.json() == synthetic_s2_paper(f"DOI:{UNKNOWN_DOI}")
    assert body["externalIds"]["DOI"] == UNKNOWN_DOI
    assert len(body["paperId"]) == 40
    assert body["title"] and body["abstract"] and body["authors"]


async def test_synthetic_s2_paper_oa_and_paywalled() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        oa = await client.get(_s2_path(f"DOI:{_doi_with_oa(True)}") + "?fields=title")
        pay = await client.get(_s2_path(f"DOI:{_doi_with_oa(False)}") + "?fields=title")
    assert oa.json()["openAccessPdf"]["url"].endswith(".pdf")
    # A closed paper carries an empty url: the client turns that into no PDF candidate.
    assert pay.json()["openAccessPdf"]["url"] == ""


async def test_synthetic_batch_answers_per_requested_id() -> None:
    app = create_app(synthetic=True)
    ids = ["DOI:10.1038/nature12373", "arXiv:1706.03762", f"DOI:{UNKNOWN_DOI}"]
    async with asgi_client(app) as client:
        response = await client.post(
            f"/_/{S2_HOST}{S2_GRAPH_PREFIX}batch?fields=title", json={"ids": ids}
        )
    assert response.status_code == 200
    batch = response.json()
    assert len(batch) == len(ids)  # the S2 client rejects length mismatches
    assert batch[0] == s2_paper_fixture_body("DOI:10.1038/nature12373")
    assert batch[1] == s2_paper_fixture_body("arXiv:1706.03762")
    assert batch[2] == synthetic_s2_paper(f"DOI:{UNKNOWN_DOI}")


async def test_synthetic_batch_embeds_references_when_fields_ask_for_them() -> None:
    """A batch request whose ``fields`` include ``references.*`` must answer each paper with
    its reference list embedded as bare paper objects — from the recorded ``/references``
    fixture when one exists for that id (fixtures win), else from the synthetic generator."""
    from paperz.sources.semantic_scholar import BATCH_FIELDS

    app = create_app(synthetic=True)
    ids = ["arXiv:1706.03762", "DOI:10.1038/nature12373", f"DOI:{UNKNOWN_DOI}"]
    async with asgi_client(app) as client:
        response = await client.post(
            f"/_/{S2_HOST}{S2_GRAPH_PREFIX}batch?fields={BATCH_FIELDS}", json={"ids": ids}
        )
    assert response.status_code == 200
    batch = response.json()
    assert len(batch) == len(ids)
    # A recorded paper fixture with a recorded reference list: both win, references embedded as
    # bare paper objects (no citedPaper wrapper, no contexts/intents).
    attention = batch[0]
    assert attention["title"] == s2_paper_fixture_body("arXiv:1706.03762")["title"]
    assert isinstance(attention["references"], list) and len(attention["references"]) >= 30
    assert all("citedPaper" not in ref for ref in attention["references"])  # bare paper objects
    # Most recorded references carry a paperId (a few are null in the recording).
    assert sum(1 for ref in attention["references"] if ref.get("paperId")) >= 30
    # A recorded paper without a recorded reference list gets the synthetic list embedded.
    nature12373 = batch[1]
    assert nature12373["title"] == s2_paper_fixture_body("DOI:10.1038/nature12373")["title"]
    assert nature12373["references"] == [
        item["citedPaper"] for item in synthetic_reference_items("DOI:10.1038/nature12373")
    ]
    # A fully synthetic paper gets its synthetic reference list embedded.
    synth = batch[2]
    assert synth["references"] == [
        item["citedPaper"] for item in synthetic_reference_items(f"DOI:{UNKNOWN_DOI}")
    ]
    # Without references.* fields, no reference list is attached.
    async with asgi_client(app) as client:
        plain = await client.post(
            f"/_/{S2_HOST}{S2_GRAPH_PREFIX}batch?fields=title,externalIds",
            json={"ids": ["arXiv:1706.03762"]},
        )
    assert "references" not in plain.json()[0]


async def test_synthetic_europepmc_render_url_respects_oa_in_synthetic_mode() -> None:
    """The PDF-candidate provider builds the Europe PMC render URL from the PMCID alone; in
    synthetic mode the mock only serves it when the article is deterministically OA."""
    app = create_app(synthetic=True)
    j = 0
    while not synthetic_is_oa(f"PMC{7000000 + j}"):
        j += 1
    oa_pmcid = f"PMC{7000000 + j}"
    j = 0
    while synthetic_is_oa(f"PMC{8000000 + j}"):
        j += 1
    closed_pmcid = f"PMC{8000000 + j}"
    async with asgi_client(app) as client:
        oa_response = await client.get(f"/_/www.ebi.ac.uk/europepmc/articles/{oa_pmcid}?pdf=render")
        closed_response = await client.get(
            f"/_/www.ebi.ac.uk/europepmc/articles/{closed_pmcid}?pdf=render"
        )
    assert oa_response.status_code == 200
    assert oa_response.headers["content-type"] == "application/pdf"
    assert oa_response.content.startswith(b"%PDF-")
    assert closed_response.status_code == 404


async def test_synthetic_references_endpoint_is_bounded_and_paginates() -> None:
    app = create_app(synthetic=True)
    path = _s2_path(PARENT) + "/references"
    async with asgi_client(app) as client:
        full = await client.get(f"{path}?fields=title&limit=100&offset=0")
        page1 = await client.get(f"{path}?fields=title&limit=2&offset=0")
        page2 = await client.get(f"{path}?fields=title&limit=2&offset=2")
    assert full.status_code == 200
    data = full.json()["data"]
    assert 3 <= len(data) <= 5  # bounded: the synthetic reference list stays small
    assert data == synthetic_reference_items(PARENT)
    for item in data:
        assert item["citedPaper"]["externalIds"]  # every reference is resolvable
        assert item["citedPaper"]["title"]
    dois = [
        ids["DOI"] for item in data for ids in [item["citedPaper"]["externalIds"]] if "DOI" in ids
    ]
    assert any(not synthetic_is_oa(doi) for doi in dois)  # at least one paywalled reference
    assert len(page1.json()["data"]) == 2
    assert len(page2.json()["data"]) == len(data) - 2 < 2  # last page shorter: client stops


async def test_synthetic_other_sources() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        crossref = await client.get("/_/api.crossref.org/works/10.9999%2Fpz-x?mailto=a@b.c")
        unpaywall = await client.get(f"/_/api.unpaywall.org/v2/{UNKNOWN_DOI}?email=a@b.c")
        arxiv = await client.get("/_/export.arxiv.org/api/query?id_list=2401.99999&max_results=1")
        biorxiv = await client.get("/_/api.biorxiv.org/details/biorxiv/10.1101%2Fpz-y")
        esummary = await client.get(
            "/_/eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
            "?tool=paperz&retmode=json&db=pubmed&id=99999999"
        )
        efetch = await client.get(
            "/_/eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
            "?tool=paperz&db=pubmed&id=99999999&retmode=xml"
        )
        europepmc = await client.get(
            "/_/www.ebi.ac.uk/europepmc/webservices/rest/search"
            "?query=9999999&format=json&resultType=core"
        )
    assert crossref.status_code == 200
    assert crossref.json()["message"]["DOI"] == "10.9999/pz-x"
    assert unpaywall.json()["doi"] == UNKNOWN_DOI
    assert unpaywall.json()["is_oa"] == synthetic_is_oa(UNKNOWN_DOI)
    if unpaywall.json()["is_oa"]:
        assert unpaywall.json()["best_oa_location"]["url_for_pdf"].endswith(".pdf")
    else:
        assert unpaywall.json()["best_oa_location"] is None
    assert arxiv.headers["content-type"].startswith("application/atom+xml")
    assert "2401.99999" in arxiv.text and "application/pdf" in arxiv.text
    assert biorxiv.json()["collection"][0]["version"] == "1"
    record = esummary.json()["result"]["99999999"]
    assert record["articleids"] == [{"idtype": "pubmed", "value": "99999999"}]
    assert "<PubmedArticleSet>" in efetch.text and "99999999" in efetch.text
    assert europepmc.json()["resultList"]["result"][0]["pmcid"] == "PMC9999999"


async def test_synthetic_landing_page_for_unknown_publisher_url() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get("/_/www.somepublisher.example/article/123")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'name="citation_doi" content="10.9999/pz-landing-' in response.text


async def test_pdf_shaped_requests_still_get_a_generated_pdf_in_synthetic_mode() -> None:
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        response = await client.get("/_/oa-mirror.example.org/pdf/abcdef0123456789.pdf")
        misses = await client.get("/misses")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.content.startswith(b"%PDF-") and len(response.content) > 10 * 1024
    assert misses.json() == []


async def test_without_synthetic_unknown_requests_still_404() -> None:
    app = create_app()
    async with asgi_client(app) as client:
        response = await client.get(_s2_path(f"DOI:{UNKNOWN_DOI}") + "?fields=title")
    assert response.status_code == 404


# --- acceptance: the real source clients against a synthetic server ------------


def _harness_against(mock_url: str) -> Harness:
    harness = Harness()
    harness.http = create_http_client(Settings(env="test", http_mock_url=mock_url))
    return harness


async def test_source_clients_through_synthetic_server() -> None:
    async with mock_server(synthetic=True) as mock_url:
        harness = _harness_against(mock_url)
        clients = make_clients(harness)
        try:
            unknown = Identifier(kind=IdKind.DOI, value=UNKNOWN_DOI)
            paper = await clients.s2.get_paper(unknown)
            assert paper is not None
            assert paper.ids.doi == UNKNOWN_DOI
            assert paper.title and paper.abstract

            batch = await clients.s2.get_papers(
                [Identifier(kind=IdKind.DOI, value="10.1038/nature12373"), unknown]
            )
            assert len(batch) == 2
            assert batch[0] is not None and batch[0].ids.doi == "10.1038/nature12373"
            assert batch[0].title == "Nanometer scale thermometry in a living cell"
            assert batch[1] is not None and batch[1].ids.doi == UNKNOWN_DOI

            refs = await clients.s2.get_references(unknown)
            assert refs is not None and 3 <= len(refs) <= 5
            assert all(not r.ids.is_empty() for r in refs)

            crossref = await clients.crossref.get_paper(unknown)
            assert crossref is not None and crossref.ids.doi == UNKNOWN_DOI and crossref.title

            arxiv_paper = await clients.arxiv.get_paper(
                Identifier(kind=IdKind.ARXIV, value="2401.99999")
            )
            assert arxiv_paper is not None and arxiv_paper.ids.arxiv_id == "2401.99999"
            assert any(
                c.url == "https://arxiv.org/pdf/2401.99999" for c in arxiv_paper.pdf_candidates
            )

            biorxiv = await clients.biorxiv.get_paper(
                Identifier(kind=IdKind.DOI, value="10.1101/pz-synthetic1")
            )
            assert biorxiv is not None and biorxiv.ids.doi == "10.1101/pz-synthetic1"
            assert biorxiv.pdf_candidates

            pubmed = await clients.pubmed.get_paper(Identifier(kind=IdKind.PMID, value="99999999"))
            assert pubmed is not None and pubmed.ids.pmid == "99999999" and pubmed.abstract

            unpaywall_paywalled = await clients.unpaywall.get_paper(
                Identifier(kind=IdKind.DOI, value=_doi_with_oa(False))
            )
            assert unpaywall_paywalled is not None
            assert unpaywall_paywalled.pdf_candidates == []
            unpaywall_oa = await clients.unpaywall.get_paper(
                Identifier(kind=IdKind.DOI, value=_doi_with_oa(True))
            )
            assert unpaywall_oa is not None and unpaywall_oa.pdf_candidates
        finally:
            await harness.aclose()


# --- generator invariants -------------------------------------------------------


@pytest.mark.parametrize(
    "paper_id,expected",
    [
        (f"DOI:{UNKNOWN_DOI}", {"DOI": UNKNOWN_DOI}),
        ("arXiv:2401.99999", {"ArXiv": "2401.99999"}),
        ("PMID:99999999", {"PubMed": "99999999"}),
        ("PMC:9999999", {"PubMedCentral": "9999999"}),
    ],
)
def test_synthetic_s2_paper_supports_every_id_kind(paper_id: str, expected: dict[str, str]) -> None:
    paper = synthetic_s2_paper(paper_id)
    assert paper["externalIds"] == expected
    assert len(paper["paperId"]) == 40


def test_synthetic_s2_and_unpaywall_agree_on_oa_status() -> None:
    """S2's openAccessPdf and Unpaywall's is_oa derive from the same hash, so the two sources
    never disagree about a DOI (which would make needs_pdf non-deterministic)."""
    for j in range(20):
        doi = SYNTHETIC_DOI_PREFIX + f"agree{j}"
        s2_oa = bool(synthetic_s2_paper(f"DOI:{doi}")["openAccessPdf"]["url"])
        assert s2_oa == synthetic_unpaywall(doi)["is_oa"] == synthetic_is_oa(doi)


def _trigrams(text: str) -> set[str]:
    """pg_trgm's trigram extraction: every word padded with two spaces in front, one behind."""
    out: set[str] = set()
    for word in text.lower().split():
        padded = f"  {word} "
        out.update(padded[i : i + 3] for i in range(len(padded) - 2))
    return out


def _trgm_similarity(a: str, b: str) -> float:
    ta, tb = _trigrams(a), _trigrams(b)
    if not ta and not tb:
        return 1.0
    return len(ta & tb) / len(ta | tb)


def test_synthetic_titles_do_not_fuzzy_collide() -> None:
    """Dedup fuzzy-matches on pg_trgm title similarity >= 0.9 + first author + year;
    distinct synthetic titles must stay well below that so synthetic papers never merge."""
    titles = [synthetic_s2_paper(f"DOI:{SYNTHETIC_DOI_PREFIX}sim{i}")["title"] for i in range(30)]
    for i, a in enumerate(titles):
        for b in titles[i + 1 :]:
            assert _trgm_similarity(a, b) < 0.9, (a, b)


async def test_synthetic_ecitmatch_answers_not_found_except_the_demo_citation() -> None:
    """R3: the mock answers NCBI ECitMatch with ``NOT_FOUND`` by default, plus one synthetic
    hit — the demo title-less reference (b3 of the demo seed) gets
    :data:`~paperz.devtools.mock_grobid.DEMO_KEY_PMID`, whose esummary record passes the
    acceptance rule."""
    from paperz.devtools.mock_grobid import (
        DEMO_KEY_FIRST_PAGE,
        DEMO_KEY_PMID,
        DEMO_KEY_VENUE,
        DEMO_KEY_VOLUME,
        DEMO_KEY_YEAR,
    )
    from paperz.devtools.mock_sources import synthetic_ecitmatch
    from paperz.sources.pubmed import journal_for_ecitmatch

    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        demo_line = (
            f"{journal_for_ecitmatch(DEMO_KEY_VENUE)}|{DEMO_KEY_YEAR}|{DEMO_KEY_VOLUME}"
            f"|{DEMO_KEY_FIRST_PAGE}|hopper|ref-demo|"
        )
        other_line = "Science|1971|171|701|shepard|ref-other|"
        response = await client.get(
            f"/_/eutils.ncbi.nlm.nih.gov/entrez/eutils/ecitmatch.cgi"
            f"?db=pubmed&retmode=xml&bdata={demo_line}%0A{other_line}"
        )
    assert response.status_code == 200
    lines = response.text.strip().splitlines()
    assert lines == [f"{demo_line}{DEMO_KEY_PMID}", f"{other_line}NOT_FOUND"]
    # the generator agrees with the endpoint
    assert synthetic_ecitmatch(f"{demo_line}\n{other_line}\n") == response.text

    # the demo PMID's esummary record passes the acceptance rule: surname/year/volume/page
    # match the demo reference, and the journal is there with its ISO abbreviation
    app = create_app(synthetic=True)
    async with asgi_client(app) as client:
        esummary = await client.get(
            f"/_/eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id={DEMO_KEY_PMID}"
        )
    record = esummary.json()["result"][DEMO_KEY_PMID]
    assert record["volume"] == DEMO_KEY_VOLUME
    assert record["pages"] == f"{DEMO_KEY_FIRST_PAGE}-112"
    assert record["pubdate"].startswith(str(DEMO_KEY_YEAR))
    assert record["source"] == "J Mock Physiol"
    assert record["fulljournalname"] == DEMO_KEY_VENUE
    assert [a["name"] for a in record["authors"]] == ["Hopper G", "Turing A"]
    # and the acceptance rule accepts it for the demo reference's key
    from paperz.references.citation_match import accept, citation_key
    from paperz.sources.pubmed import PubMedClient, _pubmed_surname

    key = citation_key(
        first_author="Grace Hopper",
        authors=["Grace Hopper", "Alan Turing"],
        year=DEMO_KEY_YEAR,
        venue=DEMO_KEY_VENUE,
        volume=DEMO_KEY_VOLUME,
        first_page=DEMO_KEY_FIRST_PAGE,
    )
    assert key is not None
    candidate = PubMedClient.__new__(PubMedClient)  # _record_to_candidate is pure mapping
    mapped = PubMedClient._record_to_candidate(candidate, record, DEMO_KEY_PMID)
    assert accept(key, [mapped]) is mapped
    assert mapped.surnames == tuple(_pubmed_surname(a["name"]) for a in record["authors"])
