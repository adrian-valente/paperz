"""Adversarial review tests for the PR "resolve unresolved references" task (polish round).

Focus areas from the review brief:
(a) false-positive matches — ``is_confident_match`` and the GROBID<->edge
 ``titles_close`` + author/year rule must never attach a reference to the WRONG paper
 (near-duplicate titles: 'X' vs 'X in French', versions, same first author);
(b) the junk filter must never drop a reference that has any id;
(c) idempotency, the <=60-search cap, and failure handling (breaker open must not fail the
 parse step);
(d) the out-of-lane wiring in ``pipeline/steps/__init__.py``.

No live network: respx via ``tests.fixture_support.mocked_sources``, in-memory repos, fakes.
"""

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.blobstore import sha256_hex
from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import (
    FakeGrobidClient,
    FakePdfCandidateProvider,
    FakeSourceClient,
    InMemoryBlobStore,
)
from paperz.contracts.pipeline import StepName, StepResult
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper
from paperz.core.settings import Settings
from paperz.models.papers import Citation, Paper
from paperz.pipeline.reference_resolution import (
    MAX_SEARCHES_PER_PAPER,
    RawReferenceFields,
    is_confident_match,
    is_plausible_reference_title,
    resolve_raw_references,
)
from paperz.pipeline.references import apply_grobid_references
from paperz.pipeline.steps import ParseStep, build_steps
from paperz.sources.semantic_scholar import BASE_URL as S2_BASE
from paperz.sources.semantic_scholar import PAPER_FIELDS
from tests.fixture_support import Harness, key_for, mocked_sources
from tests.test_reference_edge_matching import (
    add_cited_with_first_author,
    doc,
    edges_of,
    mention,
    ref,
)
from tests.test_reference_resolution import (
    COLA_TITLE,
    add_raw_edge,
    make_citing,
    make_harness_clients,
    s2_body,
)
from tests.test_steps_parse import make_ctx, pdf_bytes, seed_paper_with_pdf

ATTN = "Attention is all you need"
ATTN_FRENCH = "Attention is all you need in French"


def s2_match_key(title: str) -> Any:
    url = f"{S2_BASE}/paper/search/match?" + urlencode({"query": title, "fields": PAPER_FIELDS})
    return key_for("GET", url)


def _candidate(title: str, year: int | None, first_author: str | None, doi: str) -> SourcePaper:
    return SourcePaper(
        source=SourceName.S2,
        ids=ExternalIds(doi=doi),
        title=title,
        year=year,
        authors=[SourceAuthor(name=first_author)] if first_author else [],
    )


# --- (a) search acceptance must reject near-duplicate superset titles -----------------------


def test_review_confident_match_rejects_superset_title_same_author() -> None:
    """'X' vs 'X in French' (same first author, year within ±1) is a DIFFERENT paper: the
    containment arm of the search acceptance must not declare it a confident match."""
    fields = RawReferenceFields(title=ATTN, year=2017, first_author="Ashish Vaswani")
    assert not is_confident_match(
        _candidate(ATTN_FRENCH, 2018, "Ashish Vaswani", "10.9999/french"), fields
    ), "search acceptance attached the 'in French' variant to the 'Attention' reference"
    # a longer (>= 5 word) title, so the containment arm fires regardless of the ratio
    deep = "Deep residual learning for image recognition"
    fields2 = RawReferenceFields(title=deep, year=2016, first_author="Kaiming He")
    assert not is_confident_match(
        _candidate(deep + " in French", 2015, "Kaiming He", "10.9999/deep-fr"), fields2
    ), "search acceptance attached a superset title to the ResNet reference"
    # version suffix
    assert not is_confident_match(
        _candidate(ATTN + " (v2)", 2017, "Ashish Vaswani", "10.9999/v2"), fields
    ), "search acceptance attached a '(v2)' variant to the 'Attention' reference"


def test_review_confident_match_rejects_near_duplicate_with_unknown_author_side() -> None:
    """Surname corroboration only counts when BOTH sides name a first author; a candidate
    without authors must not be accepted on title+year alone for a near-duplicate title."""
    fields = RawReferenceFields(title=ATTN, year=2017, first_author="Ashish Vaswani")
    assert not is_confident_match(_candidate(ATTN_FRENCH, 2017, None, "10.9999/fr2"), fields)


# --- (b) junk filter collateral damage (id-less real titles with body words) ----------------


def test_review_junk_filter_drops_real_title_containing_body_word() -> None:
    """A real (id-less) reference title that happens to contain the word 'we' is dropped by
    the body-phrase rule — data loss the heuristic accepts; recorded here as evidence."""
    title = "Do we need hundreds of classifiers to solve real world problems"
    assert is_plausible_reference_title(title), f"real title wrongly filtered as junk: {title!r}"


# --- (a) GROBID <-> existing-edge matching must not attach near-duplicates -------------------


@pytest.mark.db
async def test_review_grobid_near_duplicate_same_first_author_does_not_attach(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=ATTN, year=2017, first_author="Ashish Vaswani", doi="10.5555/attn"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [ref("b1", title=ATTN_FRENCH, authors=["Ashish Vaswani"], year=2018)],
        [mention("b1", "See the French variant.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    # The French variant is a different paper: it must become its own raw citation, never
    # attach to the 'Attention is all you need' edge.
    assert stats.matched_edges == 0, (
        "near-duplicate title with same first author attached to the wrong edge"
    )
    assert stats.raw_edges_created == 1
    edges = await edges_of(db_session, citing.id)
    assert len(edges) == 2
    assert sum(1 for e in edges if e.cited_id == cited.id) == 1
    assert sum(1 for e in edges if e.cited_id is None) == 1


@pytest.mark.db
async def test_review_grobid_superset_title_without_ref_authors_does_not_attach(
    db_session: AsyncSession,
) -> None:
    """No authors on the GROBID reference: the containment+years fallback must not attach
    'X in French' to the edge of 'X'."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=ATTN, year=2017, first_author="Ashish Vaswani", doi="10.5555/attn"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc([ref("b1", title=ATTN_FRENCH, year=2018)], [mention("b1", "Mention.")])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0, (
        "author-less containment fallback attached a near-duplicate to the wrong edge"
    )
    assert stats.raw_edges_created == 1


@pytest.mark.db
async def test_review_grobid_superset_title_cited_stub_without_authors_does_not_attach(
    db_session: AsyncSession,
) -> None:
    """The cited paper is a stub without author rows (S2 gave no authors): the reference's
    surname then has nothing to corroborate against and the containment+years fallback must
    not attach 'X in French' to the edge of 'X'."""
    citing = await make_citing(db_session)
    cited = Paper(doi="10.5555/attn", title=ATTN, year=2017)  # no PaperAuthor rows
    db_session.add(cited)
    await db_session.flush()
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc(
        [ref("b1", title=ATTN_FRENCH, authors=["Ashish Vaswani"], year=2018)],
        [mention("b1", "Mention.")],
    )
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0, (
        "near-duplicate attached although the cited stub has no first author to corroborate"
    )
    assert stats.raw_edges_created == 1


@pytest.mark.db
async def test_review_grobid_near_duplicate_distant_year_does_not_attach(
    db_session: AsyncSession,
) -> None:
    """Regression (should pass): a near-duplicate title whose year is > ±1 away never
    attaches, whatever the authors."""
    citing = await make_citing(db_session)
    cited = await add_cited_with_first_author(
        db_session, title=ATTN, year=2017, first_author="Ashish Vaswani", doi="10.5555/attn"
    )
    db_session.add(Citation(citing_id=citing.id, cited_id=cited.id, sources=["s2"], contexts={}))
    await db_session.flush()

    d = doc([ref("b1", title=ATTN_FRENCH, authors=["Ashish Vaswani"], year=2020)], [])
    stats = await apply_grobid_references(db_session, citing=citing, doc=d, depth=0)
    assert stats.matched_edges == 0 and stats.raw_edges_created == 1


# --- (a) end-to-end: title-search resolution must not resolve to a near-duplicate -----------


@pytest.mark.db
async def test_review_resolution_does_not_resolve_raw_ref_to_near_duplicate_candidate(
    db_session: AsyncSession,
) -> None:
    citing = await make_citing(db_session)
    edge = await add_raw_edge(db_session, citing, f"Ashish Vaswani. {ATTN}. (2017).")
    h = Harness()
    extra = {
        s2_match_key(ATTN): httpx.Response(
            200,
            json=s2_body(
                ATTN_FRENCH,
                year=2018,
                author="Ashish Vaswani",
                s2_id="ee" * 20,
                doi="10.5555/french",
            ),
        )
    }
    with mocked_sources([SourceName.S2, SourceName.CROSSREF], extra=extra):
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.resolved == 0 and stats.left_unresolved == 1, (
        "raw reference resolved to the 'in French' near-duplicate (wrong paper)"
    )
    await db_session.refresh(edge)
    assert edge.cited_id is None
    wrong = (
        (await db_session.execute(select(Paper).where(Paper.doi == "10.5555/french")))
        .scalars()
        .all()
    )
    assert wrong == [], "a stub for the wrong (near-duplicate) paper was created"


# --- (c) cap counts both sources; default cap is 60 ------------------------------------------


@pytest.mark.db
async def test_review_search_cap_counts_s2_and_crossref_per_paper(
    db_session: AsyncSession,
) -> None:
    assert MAX_SEARCHES_PER_PAPER == 60
    citing = await make_citing(db_session)
    for i in range(3):
        await add_raw_edge(db_session, citing, f"Study of topic {i} mechanisms. (2020).")
    h = Harness()
    with mocked_sources([SourceName.S2, SourceName.CROSSREF]):  # everything 404
        stats = await resolve_raw_references(
            db_session, citing=citing, clients=make_harness_clients(h), cache=h.cache
        )
    await h.aclose()
    assert stats.searches == 6  # 3 raw refs x (S2 match + Crossref) — both count towards the cap
    assert stats.capped is False and stats.left_unresolved == 3


# --- (c) breaker open must not fail the parse step -------------------------------------------


TEI_ONE_RAW_REF = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt><title type="main">Citing paper</title></titleStmt></fileDesc>
<profileDesc><abstract><p><s>We study corpora.</s></p></abstract></profileDesc></teiHeader>
<text><body>
<div><head>1 Introduction</head>
<p><s>We cite the acceptability corpus <ref type="bibr" target="#b0">[1]</ref> here.</s></p></div>
</body>
<back><listBibl>
<biblStruct xml:id="b0">
  <analytic><title level="a">Corpus of linguistic acceptability</title>
    <author><persName><forename>Alex</forename><surname>Warstadt</surname></persName></author>
  </analytic>
  <monogr><title level="j">arXiv preprint</title>
    <imprint><date when="2018">2018</date></imprint></monogr>
</biblStruct>
</listBibl></back>
</text></TEI>"""


@pytest.mark.db
async def test_review_parse_step_survives_open_breakers(db_session: AsyncSession) -> None:
    pdf = pdf_bytes("review-pr-breaker")
    store = InMemoryBlobStore()
    paper, _ = await seed_paper_with_pdf(db_session, store, pdf=pdf)
    grobid = FakeGrobidClient(tei_by_sha256={sha256_hex(pdf): TEI_ONE_RAW_REF})
    h = Harness()
    await h.breaker.trip(SourceName.S2, h.clock() + timedelta(minutes=10))
    await h.breaker.trip(SourceName.CROSSREF, h.clock() + timedelta(minutes=10))
    requests: list[httpx.Request] = []

    def inspect(request: httpx.Request) -> None:
        requests.append(request)

    with mocked_sources([SourceName.S2, SourceName.CROSSREF], inspect=inspect):
        step = ParseStep(
            grobid=grobid, blob_store=store, clients=make_harness_clients(h), cache=h.cache
        )
        result = await step.run(make_ctx(db_session, paper.id))
    await h.aclose()
    assert result == StepResult.proceed(), "open breakers must not fail the parse step"
    assert requests == []
    edges = await edges_of(db_session, paper.id)
    assert len(edges) == 1 and edges[0].cited_id is None  # stays raw, retried on reprocess
    assert COLA_TITLE in (edges[0].raw_reference or "")


# --- (d) out-of-lane wiring: build_steps feeds clients (and cache) into ParseStep -----------


async def test_review_build_steps_wires_clients_into_parse_step(settings: Settings) -> None:
    clients = {SourceName.S2: FakeSourceClient(SourceName.S2)}
    registry = build_steps(
        settings=settings,
        clients=clients,
        pdf_candidates=FakePdfCandidateProvider(),
        blob_store=InMemoryBlobStore(),
        grobid=FakeGrobidClient(),
    )
    parse = registry[StepName.PARSE]
    assert isinstance(parse, ParseStep)
    assert parse._clients is clients, (
        "parse step must receive the source clients for the resolution pass"
    )
    await registry.aclose()
