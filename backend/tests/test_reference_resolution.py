"""Tests for the parse-time staging of a paper's raw (unresolved) citations
(:func:`paperz.pipeline.reference_resolution.stage_raw_references`): the S2 junk filter in
the resolve step, the local dedup, the **identifier stage** (local id lookup, one S2
``get_papers`` batch, contradiction rule, unknown-id stubs), and the classification of the edges
still raw (web / not-searchable / pending). **No title search happens at parse time** — asserted
here by inspecting every HTTP request. The background job's title searches are covered by
``test_reference_search_job.py``. respx + in-memory repos only — no live network, no real LLM.
"""

import uuid
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import PaperStatus, QueueItemKind, SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakeSourceClient,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourcePaper,
    SourceRef,
)
from paperz.core.settings import Settings
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.pipeline.reference_resolution import (
    ResolutionStats,
    classify_raw_edge,
    id_record_contradicts,
    resolve_pairs_by_ids,
    stage_raw_references,
)
from paperz.pipeline.references import GROBID_SOURCE, context_elements
from paperz.pipeline.steps.parse import ParseStep
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources.crossref import CrossrefClient
from paperz.sources.semantic_scholar import BASE_URL as S2_BASE
from paperz.sources.semantic_scholar import BATCH_FIELDS, PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources
from tests.test_steps_parse import make_ctx, pdf_bytes, seed_paper_with_pdf

pytestmark = pytest.mark.db

COLA_TITLE = "Corpus of linguistic acceptability"
COLA_S2_ID = "c01a" * 10
GPT_TITLE = "Improving language understanding with unsupervised learning"
ARXIV_ID = "2101.00001"
ARXIV_URL = f"https://arxiv.org/abs/{ARXIV_ID}"

MINIMAL_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Citing paper</title></titleStmt></fileDesc>
<profileDesc><abstract><p><s>We study corpora.</s></p></abstract></profileDesc></teiHeader>
<text><body>
<div><head>1 Introduction</head>
<p><s>We cite the acceptability corpus <ref type="bibr" target="#b0">[1]</ref> here.</s>
<s>And the language model <ref type="bibr" target="#b1">[2]</ref> too.</s>
<s>And the mock repository <ref type="bibr" target="#b2">[3]</ref> as well.</s>
<s>And the arXiv link <ref type="bibr" target="#b3">[4]</ref> too.</s></p></div>
</body>
<back><listBibl>
<biblStruct xml:id="b0">
  <analytic><title level="a">Corpus of linguistic acceptability</title>
    <author><persName><forename>Alex</forename><surname>Warstadt</surname></persName></author>
  </analytic>
  <monogr><title level="j">arXiv preprint</title>
    <imprint><date when="2018">2018</date></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b1">
  <analytic><title level="a">Improving language understanding with unsupervised learning</title>
    <author><persName><forename>Jacob</forename><surname>Devlin</surname></persName></author>
  </analytic>
  <monogr><title level="j">arXiv preprint</title>
    <imprint><date when="2018">2018</date></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b2">
  <analytic><title level="a">Notes on deterministic mock references (engineering blog)</title>
    <author><persName><forename>Mock</forename><surname>Author</surname></persName></author>
  </analytic>
  <monogr><title level="m">GitHub repository</title>
    <ptr target="https://github.com/example-org/paperz-mock-refs"/>
    <imprint><date when="2025">2025</date></imprint></monogr>
</biblStruct>
<biblStruct xml:id="b3">
  <analytic><title level="a">A synthetic arXiv-linked reference about retrieval</title>
    <author><persName><forename>Grace</forename><surname>Hopper</surname></persName></author>
  </analytic>
  <monogr><title level="m">arXiv preprint</title>
    <ptr target="https://arxiv.org/abs/2101.00001"/>
    <imprint><date when="2021">2021</date></imprint></monogr>
</biblStruct>
</listBibl></back>
</text></TEI>"""


# --- helpers ----------------------------------------------------------------------------


def s2_match_key(title: str) -> Any:
    url = f"{S2_BASE}/paper/search/match?" + urlencode({"query": title, "fields": PAPER_FIELDS})
    return key_for("GET", url)


S2_BATCH_URL = f"{S2_BASE}/paper/batch?fields={BATCH_FIELDS}"


def s2_batch_key() -> Any:
    return key_for("POST", S2_BATCH_URL)


def crossref_search_key(title: str) -> Any:
    url = "https://api.crossref.org/works?" + urlencode({"query.bibliographic": title, "rows": "5"})
    return key_for("GET", url)


def s2_body(title: str, *, year: int, author: str, s2_id: str, doi: str) -> dict[str, Any]:
    return {
        "paperId": s2_id,
        "title": title,
        "authors": [{"name": author, "authorId": "999"}],
        "year": year,
        "venue": "arXiv preprint",
        "externalIds": {"DOI": doi},
        "url": f"https://www.semanticscholar.org/paper/{s2_id}",
        "publicationDate": f"{year}-01-01",
        "referenceCount": 10,
        "openAccessPdf": {"url": "", "status": "CLOSED"},
    }


def arxiv_s2_body(
    title: str, *, year: int, author: str, arxiv_id: str, s2_id: str
) -> dict[str, Any]:
    return {
        "paperId": s2_id,
        "title": title,
        "authors": [{"name": author, "authorId": "998"}],
        "year": year,
        "venue": "arXiv preprint",
        "externalIds": {"ArXiv": arxiv_id},
        "url": f"https://www.semanticscholar.org/paper/{s2_id}",
        "publicationDate": f"{year}-01-01",
        "referenceCount": 10,
        "openAccessPdf": {"url": "", "status": "CLOSED"},
    }


def cr_item(title: str, *, year: int, family: str, doi: str) -> dict[str, Any]:
    return {
        "DOI": doi,
        "title": [title],
        "author": [{"given": "Given", "family": family}],
        "issued": {"date-parts": [[year, 1, 1]]},
        "container-title": ["arXiv preprint"],
        "resource": {"primary": {"URL": f"https://doi.org/{doi}"}},
        "URL": f"https://doi.org/{doi}",
        "type": "preprint",
    }


def cr_works_body(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"status": "ok", "message": {"total-results": len(items), "items": items}}


def make_harness_clients(h: Harness) -> Mapping[SourceName, Any]:
    s2 = SemanticScholarClient(h.source_http(SourceName.S2), cache=h.cache)
    crossref = CrossrefClient(h.source_http(SourceName.CROSSREF))
    return {SourceName.S2: s2, SourceName.CROSSREF: crossref}


async def make_citing(
    session: AsyncSession, doi: str = "10.5555/pr-citing", s2_id: str | None = None
) -> Paper:
    if s2_id is None:
        s2_id = f"{uuid.uuid4().int % 16**40:040x}"
    paper = Paper(doi=doi, s2_id=s2_id, title="The citing paper", year=2024, in_library=True)
    session.add(paper)
    await session.flush()
    return paper


async def add_raw_edge(
    session: AsyncSession,
    citing: Paper,
    raw: str,
    *,
    sources: list[str] | None = None,
    contexts: Any = None,
    raw_url: str | None = None,
    raw_title: str | None = None,
    raw_year: int | None = None,
    raw_venue: str | None = None,
    raw_volume: str | None = None,
    raw_first_page: str | None = None,
    raw_last_page: str | None = None,
    status: ReferenceSearchStatus | None = None,
) -> Citation:
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=raw,
        sources=sources or ["s2"],
        contexts=contexts if contexts is not None else [],
        raw_url=raw_url,
        raw_title=raw_title,
        raw_year=raw_year,
        raw_venue=raw_venue,
        raw_volume=raw_volume,
        raw_first_page=raw_first_page,
        raw_last_page=raw_last_page,
        search_status=status,
    )
    session.add(edge)
    await session.flush()
    return edge


async def edges_of(session: AsyncSession, citing_id: uuid.UUID) -> list[Citation]:
    rows = (
        (await session.execute(select(Citation).where(Citation.citing_id == citing_id)))
        .scalars()
        .all()
    )
    return list(rows)


async def add_library_paper(
    session: AsyncSession,
    *,
    title: str,
    year: int | None,
    s2_id: str | None = None,
    doi: str | None = None,
    arxiv_id: str | None = None,
    first_author: str | None = None,
) -> Paper:
    paper = Paper(title=title, year=year, s2_id=s2_id, doi=doi, arxiv_id=arxiv_id)
    session.add(paper)
    await session.flush()
    if first_author:
        author = Author(name=first_author)
        session.add(author)
        await session.flush()
        session.add(PaperAuthor(paper_id=paper.id, author_id=author.id, position=0))
        await session.flush()
    return paper


# --- 1. junk filter in the resolve step -------------------------------------------------


async def test_resolve_step_drops_implausible_idless_s2_refs(
    db_session: AsyncSession, settings: Settings
) -> None:
    seed_doi = "10.5555/pr-seed"
    junk1 = "We provide examples of the pre-training tasks in the following"
    junk2 = (
        "2016) rather than the standard relu, following OpenAI GPT. "
        "The training loss is the sum of the mean masked LM likelihood"
    )
    refs = [
        # with ids: always kept, whatever the title looks like
        SourceRef(
            ids=ExternalIds(doi="10.5555/pr-junk-with-id"),
            title=junk2,
            year=2016,
        ),
        # resolved reference with ids
        SourceRef(
            ids=ExternalIds(doi="10.5555/pr-r1"),
            title="A resolved reference",
            year=2020,
            authors=["Ann Author"],
        ),
        # id-less junk: dropped
        SourceRef(ids=ExternalIds(), title=junk1, raw=junk1),
        SourceRef(ids=ExternalIds(), title=junk2, raw=junk2, year=2016),
        # id-less but a real title: kept as a raw citation
        SourceRef(
            ids=ExternalIds(),
            title=COLA_TITLE,
            year=2018,
            authors=["Alex Warstadt"],
            raw=f"Alex Warstadt. {COLA_TITLE}. (2018).",
        ),
    ]
    record = SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=seed_doi, s2_id=f"{2:040x}"),
        title="Seed paper",
        authors=[SourceAuthor(name="Seed Author")],
        year=2024,
        references=refs,
    )
    paper = Paper(doi=seed_doi, status=PaperStatus.QUEUED)
    db_session.add(paper)
    await db_session.flush()
    step = ResolveStep(
        clients={SourceName.S2: FakeSourceClient(SourceName.S2, [record])}, settings=settings
    )
    ctx = StepContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        kind=QueueItemKind.PROCESS,
        session=db_session,
        enqueue=RecordingEnqueuer(),
        publish=RecordingPublisher(),
    )
    result = await step.run(ctx)
    assert result == StepResult.proceed()

    edges = await edges_of(db_session, paper.id)
    resolved = [e for e in edges if e.cited_id is not None]
    raw = [e for e in edges if e.cited_id is None]
    assert len(resolved) == 2  # pr-junk-with-id (kept despite the junk title) + pr-r1
    assert len(raw) == 1  # only the CoLA reference
    assert raw[0].raw_reference is not None and COLA_TITLE in raw[0].raw_reference
    assert all("pre-training tasks" not in (e.raw_reference or "") for e in raw)


# --- 2. local dedup resolves an in-library raw ref without any network call -------------


async def test_local_dedup_resolves_raw_ref_already_in_library(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    library = await add_library_paper(
        db_session,
        title="Corpus of Linguistic Acceptability",
        year=2019,
        s2_id=COLA_S2_ID,
        doi="10.48550/arxiv.1805.12471",
        first_author="Alex Warstadt",
    )
    edge = await add_raw_edge(
        db_session,
        citing,
        f"Alex Warstadt, Shijie Wu. {COLA_TITLE}. (2018).",
        contexts=[
            {
                "sentence": "We evaluate on CoLA.",
                "section_kind": "methods",
                "page": 3,
                "source": GROBID_SOURCE,
            }
        ],
    )
    h = Harness()
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.raw == 1 and stats.resolved == 1 and stats.local_matches == 1
    assert requests == []  # no network at all
    await db_session.refresh(edge)
    assert edge.cited_id == library.id
    assert edge.search_status is None  # linked edges have search_status NULL
    assert "s2" in edge.sources  # the raw edge's own source is kept


# --- 3. the identifier stage ---------------------------------------------------------------


async def test_identifier_stage_links_by_local_id_without_network(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    # No first author on the library row: the local fuzzy dedup cannot match, so the edge
    # reaches the identifier stage's local id lookup.
    library = await add_library_paper(
        db_session,
        title="A synthetic arXiv-linked reference about retrieval",
        year=2021,
        arxiv_id=ARXIV_ID,
    )
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
        sources=[GROBID_SOURCE],
    )
    h = Harness()
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.linked_by_id == 1 and stats.resolved == 1 and stats.local_matches == 0
    assert requests == []  # the local id lookup sufficed: no S2 call at all
    await db_session.refresh(edge)
    assert edge.cited_id == library.id and edge.search_status is None


async def test_identifier_stage_one_s2_batch_links_and_sets_metadata_fetched_at(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
        sources=[GROBID_SOURCE],
    )
    other = await add_raw_edge(
        db_session,
        citing,
        "Some other title-only reference. (2020).",
        raw_title="Some other title-only reference",
        raw_year=2020,
    )
    h = Harness()
    s2_id = "ab" * 20
    extra = {
        s2_batch_key(): httpx.Response(
            200,
            json=[
                arxiv_s2_body(
                    "A synthetic arXiv-linked reference about retrieval",
                    year=2021,
                    author="Grace Hopper",
                    arxiv_id=ARXIV_ID,
                    s2_id=s2_id,
                )
            ],
        )
    }
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra, inspect=inspect):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.linked_by_id == 1 and stats.resolved == 1
    batch_calls = [r for r in requests if r.url.path.endswith("/paper/batch")]
    assert len(batch_calls) == 1  # ONE get_papers call for all remaining identifiers
    # no title search, no Crossref at parse time
    assert not [r for r in requests if "/search/match" in str(r.url)]
    assert not [r for r in requests if "api.crossref.org" in str(r.url)]
    await db_session.refresh(edge)
    assert edge.cited_id is not None and edge.search_status is None
    assert "s2" in edge.sources
    stub = await db_session.get(Paper, edge.cited_id)
    assert stub is not None and stub.arxiv_id == ARXIV_ID and stub.discovered_from == citing.id
    assert stub.metadata_fetched_at is not None  # created from an S2 record: metadata present
    # the title-only edge stayed raw and pending
    await db_session.refresh(other)
    assert other.cited_id is None and other.search_status == ReferenceSearchStatus.PENDING


async def test_identifier_batch_slots_stay_aligned_after_an_edge_with_several_ids(
    db_session: AsyncSession,
) -> None:
    """Regression (live, 2026-12-14): an edge with several identifiers (a citation-key match
    hands over a DOI and a PMID) whose first identifier hits must still consume all of its batch
    slots. Stopping at the first hit shifted every later edge onto another edge's record: here B
    would read A's PMID slot, be linked to A's paper and merged into A's edge."""
    citing = await make_citing(db_session)
    a_title = "Receptive fields, binocular interaction and functional architecture"
    b_title = "A synthetic arXiv-linked reference about retrieval"
    a = await add_raw_edge(
        db_session,
        citing,
        "D H Hubel, T N Wiesel. (1962). J. Physiol. 160, 106\u2013154",
        raw_title=a_title,
        raw_year=1962,
        sources=[GROBID_SOURCE],
    )
    b = await add_raw_edge(
        db_session,
        citing,
        f"Grace Hopper. {b_title}. (2021).",
        raw_title=b_title,
        raw_year=2021,
        sources=[GROBID_SOURCE],
    )
    a_id, b_id = a.id, b.id
    doi = "10.5555/hubel-1962-synthetic"
    record_a = s2_body(a_title, year=1962, author="D. H. Hubel", s2_id="aa" * 20, doi=doi)
    record_a["externalIds"]["PubMed"] = "14449617"
    record_b = arxiv_s2_body(
        b_title, year=2021, author="Grace Hopper", arxiv_id=ARXIV_ID, s2_id="bb" * 20
    )
    h = Harness()
    # one slot per identifier sent: A's DOI, A's PMID (both A's record), then B's arXiv id
    extra = {s2_batch_key(): httpx.Response(200, json=[record_a, record_a, record_b])}
    with mocked_sources([SourceName.S2], extra=extra):
        stats = await resolve_pairs_by_ids(
            db_session,
            pairs=[
                (citing, a, ExternalIds(doi=doi, pmid="14449617"), "pubmed"),
                (citing, b, ExternalIds(arxiv_id=ARXIV_ID), None),
            ],
            clients=make_harness_clients(h),
        )
    await h.aclose()
    assert stats.linked == 2 and stats.merged_into_existing == 0
    a_row = await db_session.get(Citation, a_id)
    b_row = await db_session.get(Citation, b_id)
    assert a_row is not None and b_row is not None  # B was not merged away
    assert a_row.cited_id is not None and b_row.cited_id is not None
    assert a_row.cited_id != b_row.cited_id
    cited_a = await db_session.get(Paper, a_row.cited_id)
    cited_b = await db_session.get(Paper, b_row.cited_id)
    assert cited_a is not None and cited_a.doi == doi
    assert cited_b is not None and cited_b.arxiv_id == ARXIV_ID


async def test_identifier_stage_contradicting_record_is_not_linked(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
    )
    h = Harness()
    extra = {
        s2_batch_key(): httpx.Response(
            200,
            json=[
                arxiv_s2_body(
                    "A completely different work about graphs",
                    year=2019,
                    author="Bob Other",
                    arxiv_id=ARXIV_ID,
                    s2_id="cd" * 20,
                )
            ],
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.linked_by_id == 0 and stats.resolved == 0
    await db_session.refresh(edge)
    assert edge.cited_id is None
    # the reference goes on to the title search: pending, not linked by the contradicting id
    assert edge.search_status == ReferenceSearchStatus.PENDING


async def test_identifier_stage_unknown_id_creates_a_reference_from_id_and_written_fields(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021). arXiv preprint.",
        raw_url=ARXIV_URL,
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
        raw_venue="arXiv preprint",
        sources=[GROBID_SOURCE],
    )
    h = Harness()
    # S2 does not know the id: the live API's 400 for an all-unknown batch.
    extra = {s2_batch_key(): httpx.Response(400, json={"error": "No valid paper ids given"})}
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.stubs_from_unknown_ids == 1 and stats.linked_by_id == 1
    await db_session.refresh(edge)
    assert edge.cited_id is not None and edge.search_status is None
    stub = await db_session.get(Paper, edge.cited_id)
    assert stub is not None
    assert stub.arxiv_id == ARXIV_ID  # the reference was created from the id...
    assert (
        stub.title == "A synthetic arXiv-linked reference about retrieval"
    )  # ...plus the written fields
    assert stub.year == 2021 and stub.venue == "arXiv preprint"
    assert stub.discovered_from == citing.id and stub.status == PaperStatus.UNPROCESSED
    assert not stub.in_library
    assert stub.metadata_fetched_at is None  # fetched later, by the references step or the backfill


async def test_identifier_stage_s2_unavailable_never_fails_and_makes_no_search_call(
    db_session: AsyncSession,
) -> None:
    """The regression: S2 unavailable at parse time — the identifier edges stay raw and pending,
    the parse staging never fails, and NO Crossref / search/match call is made."""
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
        raw_title="A synthetic arXiv-linked reference about retrieval",
        raw_year=2021,
    )
    title_only = await add_raw_edge(
        db_session,
        citing,
        "Some other title-only reference. (2020).",
        raw_title="Some other title-only reference",
        raw_year=2020,
    )
    h = Harness()
    await h.breaker.trip(SourceName.S2, h.clock() + timedelta(minutes=10))
    await h.breaker.trip(SourceName.CROSSREF, h.clock() + timedelta(minutes=10))
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        stats = await stage_raw_references(  # must not raise
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.sources_unavailable == ["s2"]
    assert stats.linked_by_id == 0 and stats.resolved == 0
    assert (
        requests == []
    )  # the open breakers raised before any HTTP: no S2 batch, no search, no Crossref
    for raw_edge in (edge, title_only):
        await db_session.refresh(raw_edge)
        assert raw_edge.cited_id is None
        assert raw_edge.search_status == ReferenceSearchStatus.PENDING


async def test_identifier_stage_merges_into_an_existing_edge(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    library = await add_library_paper(
        db_session,
        title="A synthetic arXiv-linked reference about retrieval",
        year=2021,
        arxiv_id=ARXIV_ID,
    )
    existing = Citation(
        citing_id=citing.id,
        cited_id=library.id,
        sources=["s2"],
        contexts=[{"sentence": "S2 context.", "section_kind": None, "page": None, "source": "s2"}],
    )
    db_session.add(existing)
    await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
        sources=[GROBID_SOURCE],
        contexts=[
            {
                "sentence": "We use the retrieval reference.",
                "section_kind": "methods",
                "page": 2,
                "source": GROBID_SOURCE,
            }
        ],
    )
    await db_session.flush()
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.merged_into_existing == 1 and stats.resolved == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1  # never two citations to the same cited paper
    assert edges[0].id == existing.id and edges[0].cited_id == library.id
    assert set(edges[0].sources) == {"s2", GROBID_SOURCE}
    sentences = [e["sentence"] for e in context_elements(edges[0].contexts)]
    assert sorted(sentences) == ["S2 context.", "We use the retrieval reference."]
    assert edges[0].search_status is None


async def test_identifier_stage_skips_self_citation(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    citing.arxiv_id = ARXIV_ID
    # the citing paper's own title matches the written one, so the id does not contradict it
    citing.title = "A synthetic arXiv-linked reference about retrieval"
    await db_session.flush()
    edge = await add_raw_edge(
        db_session,
        citing,
        "Grace Hopper. A synthetic arXiv-linked reference about retrieval. (2021).",
        raw_url=ARXIV_URL,
    )
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.skipped_self == 1
    await db_session.refresh(edge)
    assert edge.cited_id is None  # self-citations are skipped


# --- 4. classification of the edges still raw --------------------------------------------


async def test_classification_web_not_searchable_pending(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    web = await add_raw_edge(
        db_session,
        citing,
        "Mock Author. Notes on deterministic mock references (engineering blog). (2025).",
        raw_url="https://github.com/example-org/paperz-mock-refs",
        raw_title="Notes on deterministic mock references (engineering blog)",
        raw_year=2025,
        sources=[GROBID_SOURCE],
    )
    junk = await add_raw_edge(
        db_session,
        citing,
        "We provide examples of the pre-training tasks in the following",
        sources=[GROBID_SOURCE],  # not S2-only: not deleted by the stored-junk rule
    )
    titled = await add_raw_edge(
        db_session,
        citing,
        "Some other title-only reference. (2020).",
        raw_title="Some other title-only reference",
        raw_year=2020,
    )
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.web == 1 and stats.not_searchable == 1 and stats.pending == 1
    for edge, status in (
        (web, ReferenceSearchStatus.WEB),
        (junk, ReferenceSearchStatus.NOT_SEARCHABLE),
        (titled, ReferenceSearchStatus.PENDING),
    ):
        await db_session.refresh(edge)
        assert edge.cited_id is None
        assert edge.search_status == status
    # a university PDF link is not a web reference (it ends in .pdf)
    pdf_edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference="A university-hosted paper. (2020).",
        sources=[GROBID_SOURCE],
        contexts=[],
        raw_url="https://cs.stanford.edu/~someone/paper.pdf",
    )
    db_session.add(pdf_edge)
    await db_session.flush()
    assert classify_raw_edge(pdf_edge) == ReferenceSearchStatus.PENDING


async def test_classification_citation_key_makes_a_titleless_edge_pending(
    db_session: AsyncSession,
) -> None:
    """R3: a raw edge with no plausible title but a usable citation key (first-author surname +
    year + venue + volume or first page) is ``pending`` — the background job key-matches it;
    without the key it is ``not_searchable``."""
    from paperz.pipeline.reference_resolution import edge_citation_key

    citing = await make_citing(db_session)
    keyed = await add_raw_edge(
        db_session,
        citing,
        "D H Hubel, T N Wiesel. (1962).",
        raw_year=1962,
        raw_venue="J. Physiol.",
        raw_volume="160",
        raw_first_page="106",
        raw_last_page="154",
        sources=[GROBID_SOURCE],
    )
    no_key = await add_raw_edge(
        db_session,
        citing,
        "D H Hubel, T N Wiesel. (1962).",
        raw_year=1962,
        raw_venue="J. Physiol.",
        sources=[GROBID_SOURCE],
    )
    no_venue = await add_raw_edge(
        db_session,
        citing,
        "D H Hubel, T N Wiesel. (1962).",
        raw_year=1962,
        raw_volume="160",
        raw_first_page="106",
        sources=[GROBID_SOURCE],
    )
    await db_session.flush()
    assert edge_citation_key(keyed) is not None
    assert edge_citation_key(no_key) is None
    assert edge_citation_key(no_venue) is None
    assert classify_raw_edge(keyed) == ReferenceSearchStatus.PENDING
    assert classify_raw_edge(no_key) == ReferenceSearchStatus.NOT_SEARCHABLE
    assert classify_raw_edge(no_venue) == ReferenceSearchStatus.NOT_SEARCHABLE
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.pending == 1 and stats.not_searchable == 2
    await db_session.refresh(keyed)
    assert keyed.search_status == ReferenceSearchStatus.PENDING


async def test_reparse_resets_the_search_status_to_pending(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session,
        citing,
        "Some other title-only reference. (2020).",
        raw_title="Some other title-only reference",
        raw_year=2020,
        status=ReferenceSearchStatus.NO_MATCH,  # decided by the background job earlier
    )
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        stats = await stage_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h)
        )
    await h.aclose()
    assert stats.pending == 1
    await db_session.refresh(edge)
    assert edge.search_status == ReferenceSearchStatus.PENDING


async def test_stored_s2_junk_raw_edges_are_removed(db_session: AsyncSession) -> None:
    # Raw rows stored before the resolve step's junk filter existed (BERT's two S2 fragments).
    citing = await make_citing(db_session)
    await add_raw_edge(
        db_session, citing, "We provide examples of the pre-training tasks in the following"
    )
    await add_raw_edge(
        db_session,
        citing,
        "2016) rather than the standard relu, following OpenAI GPT. The training loss is the sum "
        "of the mean masked LM likelihood and the mean next sentence prediction likelihood. (2016)",
    )
    kept_s2 = await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018)")
    # Same junk text but GROBID also saw it: not an S2-only row, kept.
    kept_grobid = await add_raw_edge(
        db_session,
        citing,
        "We provide examples of the pre-training tasks in the following",
        sources=["grobid", "s2"],
    )
    stats = await stage_raw_references(db_session, citing=citing, clients={})
    assert stats.junk_removed == 2
    remaining = {edge.id for edge in await edges_of(db_session, citing.id)}
    assert remaining == {kept_s2.id, kept_grobid.id}
    # Idempotent: nothing more to remove.
    again = await stage_raw_references(db_session, citing=citing, clients={})
    assert again.junk_removed == 0


# --- 5. contradiction helper ---------------------------------------------------------------


def test_id_record_contradicts() -> None:
    written = "A synthetic arXiv-linked reference about retrieval"
    assert id_record_contradicts(written, written) is False
    assert (
        id_record_contradicts(
            written, "A synthetic arXiv-linked reference about retrieval: a reply"
        )
        is False
    )
    assert id_record_contradicts(written, "A completely different work about graphs") is True
    # a non-plausible written title never blocks the id
    assert id_record_contradicts("We provide examples of the following", "Whatever else") is False
    assert id_record_contradicts(None, "Whatever") is False
    assert id_record_contradicts(written, None) is False


# --- 6. parse step wiring: no title search, statuses set ------------------------------------


async def test_parse_step_stages_raw_refs_and_never_searches(
    db_session: AsyncSession,
) -> None:
    """Full parse step with real source clients (respx): the TEI's references become one linked
    edge (the arXiv link, via one S2 batch), one web edge and one pending edge — and NO request
    ever hits S2 search/match or Crossref."""
    pdf = pdf_bytes("pr-staging")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    paper.in_library = True
    await db_session.flush()
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): MINIMAL_TEI})
    h = Harness()
    s2_id = "ef" * 20
    extra = {
        s2_batch_key(): httpx.Response(
            200,
            json=[
                arxiv_s2_body(
                    "A synthetic arXiv-linked reference about retrieval",
                    year=2021,
                    author="Grace Hopper",
                    arxiv_id=ARXIV_ID,
                    s2_id=s2_id,
                )
            ],
        )
    }
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra, inspect=inspect):
        step = ParseStep(
            grobid=grobid, blob_store=store, clients=make_harness_clients(h), cache=h.cache
        )
        result = await step.run(make_ctx(db_session, paper.id))
    await h.aclose()
    assert result == StepResult.proceed()
    # no title search happened anywhere in the parse step
    assert not [r for r in requests if "/search/match" in str(r.url)]
    assert not [
        r
        for r in requests
        if "api.crossref.org" in str(r.url) and "query.bibliographic" in str(r.url)
    ]
    batch_calls = [r for r in requests if r.url.path.endswith("/paper/batch")]
    assert len(batch_calls) == 1

    edges = await edges_of(db_session, paper.id)
    linked = [e for e in edges if e.cited_id is not None]
    web = [e for e in edges if e.search_status == ReferenceSearchStatus.WEB]
    pending = [e for e in edges if e.search_status == ReferenceSearchStatus.PENDING]
    not_searchable = [e for e in edges if e.search_status == ReferenceSearchStatus.NOT_SEARCHABLE]
    assert len(linked) == 1 and linked[0].search_status is None
    stub = await db_session.get(Paper, linked[0].cited_id)
    assert stub is not None and stub.arxiv_id == ARXIV_ID and stub.metadata_fetched_at is not None
    assert len(web) == 1 and "github.com" in (web[0].raw_url or "")
    assert len(pending) == 2  # the CoLA and GPT title-only references
    assert not_searchable == []
    assert len(edges) == 4


async def test_parse_step_without_clients_skips_staging(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = pdf_bytes("pr-wiring")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): MINIMAL_TEI})
    calls: list[dict[str, Any]] = []

    async def fake_stage(session: Any, **kwargs: Any) -> ResolutionStats:
        calls.append(kwargs)
        return ResolutionStats(raw=0)

    monkeypatch.setattr("paperz.pipeline.steps.parse.stage_raw_references", fake_stage)
    h = Harness()
    step = ParseStep(
        grobid=grobid, blob_store=store, clients=make_harness_clients(h), cache=h.cache
    )
    result = await step.run(make_ctx(db_session, paper.id))
    assert result == StepResult.proceed()
    assert len(calls) == 1
    assert calls[0]["citing"].id == paper.id
    assert isinstance(calls[0]["doc"], ParsedDocument)

    # without clients the staging is skipped
    calls.clear()
    step2 = ParseStep(grobid=grobid, blob_store=store)
    await step2.run(make_ctx(db_session, paper.id))
    assert calls == []
    await h.aclose()


# --- 7. idempotency ---------------------------------------------------------------------


async def test_rerunning_the_staging_is_idempotent(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    library = await add_library_paper(
        db_session,
        title="Corpus of Linguistic Acceptability",
        year=2019,
        s2_id=COLA_S2_ID,
        doi="10.48550/arxiv.1805.12471",
        first_author="Alex Warstadt",
    )
    await add_raw_edge(db_session, citing, f"Alex Warstadt. {COLA_TITLE}. (2018).")
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):
        clients = make_harness_clients(h)
        r1 = await stage_raw_references(db_session, citing=citing, clients=clients)
        r2 = await stage_raw_references(db_session, citing=citing, clients=clients)
    await h.aclose()
    assert r1.resolved == 1 and r2.raw == 0 and r2.resolved == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id == library.id
