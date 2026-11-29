"""Tests for the PR "resolve unresolved references" pass: the S2 junk filter in the resolve step,
and :func:`paperz.pipeline.reference_resolution.resolve_raw_references` (title search over S2
``/paper/search/match`` + Crossref ``query.bibliographic``, confident-match acceptance, merging
into existing edges, the search cap, breaker-open behaviour, caching, idempotency) plus the parse
step wiring. respx + in-memory repos only — no live network, no real LLM.
"""

import json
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
from paperz.contracts.domain import PaperStatus, QueueItemKind, SectionKind, SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakeSourceClient,
    InMemoryBlobStore,
    RecordingEnqueuer,
    RecordingPublisher,
)
from paperz.contracts.parsing import CitationMention, ParsedDocument, ParsedReference, ParsedSection
from paperz.contracts.pipeline import StepContext, StepResult
from paperz.contracts.sources import (
    ExternalIds,
    SourceAuthor,
    SourcePaper,
    SourceRef,
)
from paperz.core.settings import Settings
from paperz.models.papers import Author, Citation, Paper, PaperAuthor
from paperz.pipeline.reference_resolution import (
    ResolutionStats,
    resolve_raw_references,
)
from paperz.pipeline.references import GROBID_SOURCE, apply_grobid_references, context_elements
from paperz.pipeline.steps.parse import ParseStep
from paperz.pipeline.steps.resolve import ResolveStep
from paperz.sources.crossref import CrossrefClient
from paperz.sources.semantic_scholar import BASE_URL as S2_BASE
from paperz.sources.semantic_scholar import PAPER_FIELDS, SemanticScholarClient
from tests.fixture_support import Harness, key_for, mocked_sources
from tests.test_steps_parse import make_ctx, pdf_bytes, seed_paper_with_pdf

pytestmark = pytest.mark.db

COLA_TITLE = "Corpus of linguistic acceptability"
COLA_S2_ID = "c01a" * 10
GPT_TITLE = "Improving language understanding with unsupervised learning"

MINIMAL_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Citing paper</title></titleStmt></fileDesc>
<profileDesc><abstract><p><s>We study corpora.</s></p></abstract></profileDesc></teiHeader>
<text><body>
<div><head>1 Introduction</head>
<p><s>We cite the acceptability corpus <ref type="bibr" target="#b0">[1]</ref> here.</s>
<s>And the language model <ref type="bibr" target="#b1">[2]</ref> too.</s></p></div>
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
</listBibl></back>
</text></TEI>"""


# --- helpers ----------------------------------------------------------------------------


def s2_match_key(title: str) -> Any:
    url = f"{S2_BASE}/paper/search/match?" + urlencode({"query": title, "fields": PAPER_FIELDS})
    return key_for("GET", url)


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


async def make_citing(session: AsyncSession, doi: str = "10.5555/pr-citing") -> Paper:
    paper = Paper(doi=doi, s2_id=f"{1:040x}", title="The citing paper", year=2024)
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
) -> Citation:
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=raw,
        sources=sources or ["s2"],
        contexts=contexts if contexts is not None else [],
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
    first_author: str | None = None,
) -> Paper:
    paper = Paper(title=title, year=year, s2_id=s2_id, doi=doi)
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
        depth=0,
        exploration_run_id=None,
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
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.raw == 1 and stats.resolved == 1 and stats.local_matches == 1
    assert stats.searches == 0 and requests == []  # no network at all
    await db_session.refresh(edge)
    assert edge.cited_id == library.id
    assert "s2" in edge.sources  # the raw edge's own source is kept


# --- 3. S2 search/match resolves a raw ref to an in-library paper -----------------------


async def test_s2_search_match_resolves_raw_ref_to_library_paper(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    library = await add_library_paper(
        db_session,
        title="The Corpus of Linguistic Acceptability (CoLA)",  # pg_trgm < 0.9: local fuzzy misses
        year=2019,
        s2_id=COLA_S2_ID,
        doi="10.48550/arxiv.1805.12471",
    )
    edge = await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018).")
    h = Harness()
    extra = {
        s2_match_key(COLA_TITLE): httpx.Response(
            200,
            json=s2_body(
                "Corpus of Linguistic Acceptability",
                year=2018,
                author="Alex Warstadt",
                s2_id=COLA_S2_ID,
                doi="10.48550/arxiv.1805.12471",
            ),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.resolved == 1 and stats.searches == 1 and stats.local_matches == 0
    await db_session.refresh(edge)
    assert edge.cited_id == library.id  # matched by the candidate's s2 id, no new paper
    assert "s2" in edge.sources
    papers = (
        (await db_session.execute(select(Paper).where(Paper.s2_id == COLA_S2_ID))).scalars().all()
    )
    assert len(papers) == 1


# --- 4. Crossref fallback creates a stub ------------------------------------------------


async def test_crossref_fallback_creates_stub_with_depth(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(
        db_session, citing, f"Jacob Devlin, Ming-Wei Chang. {GPT_TITLE}. (2018)."
    )
    h = Harness()
    extra = {
        crossref_search_key(GPT_TITLE): httpx.Response(
            200,
            json=cr_works_body([cr_item(GPT_TITLE, year=2018, family="Devlin", doi="10.5555/gpt")]),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache, depth=1
        )
    await h.aclose()
    # S2 404 (no fixture) -> Crossref hit: two searches.
    assert stats.searches == 2 and stats.resolved == 1 and stats.left_unresolved == 0
    await db_session.refresh(edge)
    assert edge.cited_id is not None
    assert "crossref" in edge.sources
    stub = await db_session.get(Paper, edge.cited_id)
    assert stub is not None and stub.doi == "10.5555/gpt"
    assert stub.discovered_from == citing.id and stub.min_depth == 2  # depth + 1


# --- 5. rejections: wrong year / different first author / similar but different title ---


async def _run_rejection(
    db_session: AsyncSession, candidate_body: dict[str, Any]
) -> tuple[ResolutionStats, Citation]:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(db_session, citing, f"Alex Warstadt. {COLA_TITLE}. (2018).")
    h = Harness()
    extra = {s2_match_key(COLA_TITLE): httpx.Response(200, json=candidate_body)}
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    return stats, edge


async def test_rejects_wrong_year(db_session: AsyncSession) -> None:
    stats, edge = await _run_rejection(
        db_session,
        s2_body(
            COLA_TITLE.title(), year=2015, author="Alex Warstadt", s2_id="ab" * 20, doi="10.5555/x"
        ),
    )
    assert stats.left_unresolved == 1 and stats.resolved == 0
    await db_session.refresh(edge)
    assert edge.cited_id is None


async def test_rejects_different_first_author(db_session: AsyncSession) -> None:
    stats, edge = await _run_rejection(
        db_session,
        s2_body(
            COLA_TITLE.title(), year=2018, author="Bob Other", s2_id="cd" * 20, doi="10.5555/y"
        ),
    )
    assert stats.left_unresolved == 1
    await db_session.refresh(edge)
    assert edge.cited_id is None


async def test_rejects_similar_but_different_title(db_session: AsyncSession) -> None:
    stats, edge = await _run_rejection(
        db_session,
        s2_body(
            "Corpus of linguistic acceptability in French",
            year=2018,
            author="Alex Warstadt",
            s2_id="ef" * 20,
            doi="10.5555/z",
        ),
    )
    assert stats.left_unresolved == 1
    await db_session.refresh(edge)
    assert edge.cited_id is None


async def test_negative_search_result_is_cached_in_external_cache(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018).")
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):  # S2 404, Crossref 404
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    assert stats.left_unresolved == 1 and stats.searches == 2
    key = f"refsearch:s2:{COLA_TITLE.lower()}"
    cached = await h.cache.get(key)
    assert cached is not None and json.loads(cached.body) is None  # negative-cached
    key_cr = f"refsearch:crossref:{COLA_TITLE.lower()}"
    cached_cr = await h.cache.get(key_cr)
    assert cached_cr is not None and json.loads(cached_cr.body) == []
    await h.aclose()


# --- 6. merge into an existing resolved edge --------------------------------------------


async def test_merges_raw_edge_into_existing_edge_to_same_paper(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    library = await add_library_paper(
        db_session,
        title="The Corpus of Linguistic Acceptability (CoLA)",
        year=2019,
        s2_id=COLA_S2_ID,
        doi="10.48550/arxiv.1805.12471",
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
        f"{COLA_TITLE}. (2018).",
        sources=[GROBID_SOURCE],
        contexts=[
            {
                "sentence": "We evaluate on CoLA.",
                "section_kind": "methods",
                "page": 3,
                "source": GROBID_SOURCE,
            }
        ],
    )
    await db_session.flush()
    h = Harness()
    extra = {
        s2_match_key(COLA_TITLE): httpx.Response(
            200,
            json=s2_body(
                "Corpus of Linguistic Acceptability",
                year=2018,
                author="Alex Warstadt",
                s2_id=COLA_S2_ID,
                doi="10.48550/arxiv.1805.12471",
            ),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.merged_into_existing == 1 and stats.resolved == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1  # never two citations to the same cited paper
    edge = edges[0]
    assert edge.id == existing.id and edge.cited_id == library.id
    assert set(edge.sources) == {"s2", GROBID_SOURCE}
    sentences = [e["sentence"] for e in context_elements(edge.contexts)]
    assert sorted(sentences) == ["S2 context.", "We evaluate on CoLA."]


# --- 7. cap and breaker -----------------------------------------------------------------


async def test_search_cap_stops_the_pass(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    e1 = await add_raw_edge(db_session, citing, "A study of alpha mechanisms. (2020).")
    e2 = await add_raw_edge(db_session, citing, "Another study of beta systems. (2021).")
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):  # everything 404
        stats = await resolve_raw_references(
            db_session,
            citing=citing,
            clients=make_harness_clients(h),
            cache=h.cache,
            max_searches=1,
        )
    await h.aclose()
    assert stats.searches == 1  # only the first edge's S2 query; Crossref skipped by the cap
    assert stats.capped is True
    assert stats.left_unresolved == 2
    for edge in (e1, e2):
        await db_session.refresh(edge)
        assert edge.cited_id is None


async def test_breaker_open_leaves_refs_raw_without_failing(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018).")
    h = Harness()
    await h.breaker.trip(SourceName.S2, h.clock() + timedelta(minutes=10))
    await h.breaker.trip(SourceName.CROSSREF, h.clock() + timedelta(minutes=10))
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        stats = await resolve_raw_references(  # must not raise
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.left_unresolved == 1 and stats.resolved == 0
    assert set(stats.sources_unavailable) == {"s2", "crossref"}
    assert requests == []  # the open breakers raised before any HTTP
    await db_session.refresh(edge)
    assert edge.cited_id is None  # stays raw; retried on the next reprocess


# --- 8. resolver cache: one HTTP search for two edges with the same title ---------------


async def test_search_results_cached_per_title(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018).")
    await add_raw_edge(db_session, citing, f"{COLA_TITLE}. (2018).")
    h = Harness()
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    extra = {
        s2_match_key(COLA_TITLE): httpx.Response(
            200,
            json=s2_body(
                "Corpus of Linguistic Acceptability",
                year=2018,
                author="Alex Warstadt",
                s2_id=COLA_S2_ID,
                doi="10.48550/arxiv.1805.12471",
            ),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra, inspect=inspect):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    match_requests = [r for r in requests if "/search/match" in str(r.url)]
    assert len(match_requests) == 1  # the second edge was served from external_cache
    assert stats.searches == 1 and stats.resolved == 1 and stats.merged_into_existing == 1
    key = f"refsearch:s2:{COLA_TITLE.lower()}"
    cached = await h.cache.get(key)
    assert cached is not None and json.loads(cached.body)["ids"]["s2_id"] == COLA_S2_ID
    edges = await edges_of(db_session, citing.id)
    # One raw edge was resolved and the other merged into it (which one survives is arbitrary).
    assert len(edges) == 1
    assert edges[0].cited_id is not None


# --- 9. idempotency: re-parse + re-resolve does not duplicate ---------------------------


async def test_reparse_and_reresolve_are_idempotent(db_session: AsyncSession) -> None:
    citing = await make_citing(db_session)
    doc = ParsedDocument(
        title="Citing",
        sections=[ParsedSection(ordinal=0, kind=SectionKind.ABSTRACT, text="Abstract.")],
        references=[
            ParsedReference(key="b1", title=GPT_TITLE, authors=["Jacob Devlin"], year=2018)
        ],
        mentions=[
            CitationMention(
                reference_key="b1",
                sentence="We build on their language model.",
                section_kind=SectionKind.INTRO,
                page=2,
            )
        ],
    )
    stats1 = await apply_grobid_references(db_session, citing=citing, doc=doc, depth=0)
    assert stats1.raw_edges_created == 1

    h = Harness()
    extra = {
        crossref_search_key(GPT_TITLE): httpx.Response(
            200,
            json=cr_works_body([cr_item(GPT_TITLE, year=2018, family="Devlin", doi="10.5555/gpt")]),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        r1 = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), doc=doc, cache=h.cache
        )
    assert r1.resolved == 1
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id is not None
    cited_id = edges[0].cited_id

    # re-parse: the GROBID reference now matches the resolved edge by title — no new raw edge
    stats2 = await apply_grobid_references(db_session, citing=citing, doc=doc, depth=0)
    assert stats2.raw_edges_created == 0 and stats2.edges_created == 0
    assert stats2.matched_edges == 1
    # re-resolve: nothing raw left, no searches
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        r2 = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), doc=doc, cache=h.cache
        )
    await h.aclose()
    assert r2.raw == 0 and r2.searches == 0
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 1 and edges[0].cited_id == cited_id
    sentences = [e["sentence"] for e in context_elements(edges[0].contexts)]
    assert sentences == ["We build on their language model."]  # deduplicated
    stubs = (
        (await db_session.execute(select(Paper).where(Paper.doi == "10.5555/gpt"))).scalars().all()
    )
    assert len(stubs) == 1


# --- 10. parse step wiring --------------------------------------------------------------


async def test_parse_step_runs_resolution_at_the_end(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = pdf_bytes("pr-wiring")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): MINIMAL_TEI})
    calls: list[dict[str, Any]] = []

    async def fake_resolve(session: Any, **kwargs: Any) -> ResolutionStats:
        calls.append(kwargs)
        return ResolutionStats(raw=0)

    monkeypatch.setattr("paperz.pipeline.steps.parse.resolve_raw_references", fake_resolve)
    h = Harness()
    clients = make_harness_clients(h)
    step = ParseStep(grobid=grobid, blob_store=store, clients=clients, cache=h.cache)
    result = await step.run(make_ctx(db_session, paper.id))
    assert result == StepResult.proceed()
    assert len(calls) == 1
    assert calls[0]["citing"].id == paper.id
    assert isinstance(calls[0]["doc"], ParsedDocument) and len(calls[0]["doc"].references) == 2
    assert calls[0]["depth"] == 0 and calls[0]["cache"] is h.cache

    # without clients the pass is skipped
    calls.clear()
    step2 = ParseStep(grobid=grobid, blob_store=store)
    await step2.run(make_ctx(db_session, paper.id))
    assert calls == []
    await h.aclose()


async def test_parse_step_end_to_end_resolves_raw_refs(
    db_session: AsyncSession,
) -> None:
    """Full parse step with real source clients (respx): the TEI's two id-less references become
    one resolved edge (Crossref hit for the GPT title) and one raw edge (no match for CoLA)."""
    pdf = pdf_bytes("pr-e2e")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): MINIMAL_TEI})
    h = Harness()
    extra = {
        crossref_search_key(GPT_TITLE): httpx.Response(
            200,
            json=cr_works_body([cr_item(GPT_TITLE, year=2018, family="Devlin", doi="10.5555/gpt")]),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        step = ParseStep(
            grobid=grobid, blob_store=store, clients=make_harness_clients(h), cache=h.cache
        )
        result = await step.run(make_ctx(db_session, paper.id))
    await h.aclose()
    assert result == StepResult.proceed()
    edges = await edges_of(db_session, paper.id)
    assert len(edges) == 2
    gpt_edge = next(e for e in edges if e.cited_id is not None)
    cola_edge = next(e for e in edges if e.cited_id is None)
    assert GPT_TITLE in (gpt_edge.raw_reference or "")
    assert "crossref" in gpt_edge.sources and GROBID_SOURCE in gpt_edge.sources
    stub = await db_session.get(Paper, gpt_edge.cited_id)
    assert stub is not None and stub.doi == "10.5555/gpt" and stub.discovered_from == paper.id
    assert COLA_TITLE in (cola_edge.raw_reference or "")
    # the GROBID mention sentences landed on the edges
    sentences = [e["sentence"] for e in context_elements(gpt_edge.contexts)]
    assert any("language model" in s for s in sentences)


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
    stats = await resolve_raw_references(db_session, citing=citing, clients={})
    assert stats.junk_removed == 2
    remaining = {edge.id for edge in await edges_of(db_session, citing.id)}
    assert remaining == {kept_s2.id, kept_grobid.id}
    # Idempotent: nothing more to remove.
    again = await resolve_raw_references(db_session, citing=citing, clients={})
    assert again.junk_removed == 0
