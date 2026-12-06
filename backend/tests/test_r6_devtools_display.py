"""R6 tests for the re-derivation devtool (``paperz.devtools.reconcile_refs``) on a seeded test
database, the eval devtool's triage metrics (``paperz.devtools.reference_eval``), and the
server-side ``display_title`` + its API wiring."""

import json

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import InMemoryBlobStore, InMemoryCacheRepo
from paperz.contracts.repos import CachedResponse
from paperz.core.http import utcnow
from paperz.devtools.reconcile_refs import format_report, reconcile_paper, run
from paperz.devtools.reference_eval import triage_metrics
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperText
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.references import ReferenceCheck
from paperz.references.display import display_title
from tests.r6_support import TEI_WRAPPER

# A small TEI document with one real reference, one table-row artifact and one junk-DOI
# fragment - enough to exercise the devtool end to end.
_TEI = """\
<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">Seed</title></titleStmt></fileDesc>
    <appInfo><application ident="GROBID" version="0.9.1"/></appInfo></teiHeader>
  <text><body><div><head>Body</head><p>Some text.</p></div>
  <div><head>References</head>
  <listBibl>
    <biblStruct xml:id="b0"><analytic><title>A real paper about graphs</title>
      <author><persName><forename>Ann</forename><surname>Lee</surname></persName></author></analytic>
      <monogr><title>Venue</title><imprint><date when="2021"/></imprint></monogr>
      <idno type="DOI">10.1038/real</idno></biblStruct>
    <biblStruct xml:id="b1"><monogr><title/>
      <idno type="DOI">&lt;0.0010.01028/35/7</idno></monogr></biblStruct>
    <biblStruct xml:id="b2"><monogr><title>0.82 0.79 91.2</title></monogr></biblStruct>
  </listBibl></div></body></text>
</TEI>
"""


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def _seed_paper(
    db_session: AsyncSession,
) -> tuple[Paper, InMemoryBlobStore, InMemoryCacheRepo]:
    """A parsed library paper: TEI blob in the store, a ``paper_texts`` row, one S2-linked edge
    (from a seeded S2 cache entry), one artifact raw edge and one invalid-identifier stub."""
    blob_store = InMemoryBlobStore()
    key = (await blob_store.put(_TEI.encode("utf-8"), namespace="tei", ext="xml")).key
    paper = Paper(
        title="Seed citing paper",
        year=2026,
        arxiv_id="2601.00001",
        status="ready",
    )
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key=key, grobid_version="0.9.1"))
    # an S2 stub + linked edge, as resolve stored them
    stub = Paper(
        title="A real paper about graphs",
        year=2021,
        doi="10.1038/real",
        status="queued",
        discovered_from=paper.id,
    )
    db_session.add(stub)
    await db_session.flush()
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=stub.id,
            raw_reference=None,
            sources=[SourceName.S2.value],
            contexts=[],
        )
    )
    # an artifact raw edge of a previous parse (a table fragment)
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=None,
            raw_reference="0.82 0.79 91.2",
            sources=["grobid"],
            contexts=[],
        )
    )
    # an invalid-identifier stub (a table number read as a DOI before R6)
    bad = Paper(
        title="Table junk",
        doi="<0.0010.01028/35/7",
        status="queued",
        discovered_from=paper.id,
    )
    db_session.add(bad)
    await db_session.flush()
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=bad.id,
            raw_reference="junk",
            sources=["grobid"],
            contexts=[],
        )
    )
    await db_session.flush()
    # the S2 response cache entry with the reference list (so load_s2_refs reads it, no edges)
    cache = InMemoryCacheRepo()
    s2_payload = {
        "source": "s2",
        "ids": {"doi": None, "arxiv_id": "2601.00001", "s2_id": None, "pmid": None, "pmcid": None},
        "title": "Seed citing paper",
        "references": [
            {
                "ids": {
                    "doi": "10.1038/real",
                    "arxiv_id": None,
                    "s2_id": None,
                    "pmid": None,
                    "pmcid": None,
                },
                "title": "A real paper about graphs",
                "year": 2021,
                "authors": ["Ann Lee"],
                "raw": None,
                "contexts": [],
                "intents": [],
                "is_influential": None,
            }
        ],
    }
    await cache.set(
        "s2:paper:arxiv:2601.00001",
        CachedResponse(
            status=200,
            body=json.dumps(s2_payload),
            content_type="application/json",
            fetched_at=utcnow(),
        ),
        ttl_s=3600.0,
    )
    return paper, blob_store, cache


@pytest.mark.db
async def test_reconcile_refs_dry_run_changes_nothing(db_session: AsyncSession) -> None:
    """The dry run executes the apply path in a transaction the caller rolls back (the CLI does
    this): inside a savepoint that is rolled back, nothing persists and the report still counts
    the changes the apply would make."""
    paper, blob_store, cache = await _seed_paper(db_session)
    before_edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    sp = await db_session.begin_nested()
    report = await run(db_session, blob_store, cache, apply=False)
    await sp.rollback()
    text = format_report(report)
    assert report.papers_scanned == 1
    assert "DRY RUN" in text
    # nothing was persisted: the artifact edge, the invalid stub and the queue are untouched
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert [e.id for e in edges] == [e.id for e in before_edges]
    assert (
        await db_session.execute(select(Paper).where(Paper.doi == "<0.0010.01028/35/7"))
    ).scalar_one_or_none() is not None
    assert (
        await db_session.execute(select(ReferenceCheck).where(ReferenceCheck.citing_id == paper.id))
    ).scalars().all() == []
    assert (
        await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalars().all() == []
    # the dry run still reports what the apply would change
    assert report.artifacts_dropped >= 1
    assert report.invalid_stubs_deleted == 1


@pytest.mark.db
async def test_reconcile_refs_apply_is_idempotent(db_session: AsyncSession) -> None:
    paper, blob_store, cache = await _seed_paper(db_session)
    report1 = await run(db_session, blob_store, cache, apply=True)
    assert report1.applied
    text = format_report(report1)
    assert "APPLY" in text
    # the artifact edge and the invalid stub are gone; the real edge survived
    edges = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(edges) == 1
    assert edges[0].cited_id is not None
    assert (
        await db_session.execute(select(Paper).where(Paper.doi == "<0.0010.01028/35/7"))
    ).scalar_one_or_none() is None
    # a reprocess item restricted to check_references was enqueued when checks were recorded
    items = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id)))
        .scalars()
        .all()
    )
    # (this seed has no ambiguous items, so possibly none - either way the run is idempotent)
    await run(db_session, blob_store, cache, apply=True)
    edges2 = (
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(edges2) == len(edges)  # idempotent: the same edges survive
    items2 = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(items2) - len(items) <= 1  # at most the same reprocess item again
    for item in items:
        assert item.analysis_substeps == ["check_references"]


@pytest.mark.db
async def test_reconcile_paper_records_pending_checks(db_session: AsyncSession) -> None:
    """A gray artifact in the TEI is recorded as a pending check and a reprocess item is
    enqueued for the check_references sub-step."""
    blob_store = InMemoryBlobStore()
    tei = TEI_WRAPPER.format(
        list_bibl="""<listBibl xmlns="http://www.tei-c.org/ns/1.0">
      <biblStruct xml:id="b0"><monogr><title>Some plausible but identity-less title here</title>
        <imprint><publisher>Some Press</publisher></imprint></monogr></biblStruct>
    </listBibl>"""
    )
    key = (await blob_store.put(tei.encode("utf-8"), namespace="tei", ext="xml")).key
    paper = Paper(title="Gray seed", arxiv_id="2601.00002", status="ready")
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key=key, grobid_version="0.9.1"))
    await db_session.flush()
    cache = InMemoryCacheRepo()
    report = await reconcile_paper(db_session, blob_store, cache, paper, apply=True)
    assert report.checks_recorded == 1
    checks = (
        (
            await db_session.execute(
                select(ReferenceCheck).where(ReferenceCheck.citing_id == paper.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(checks) == 1 and checks[0].state == "pending"
    items = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id)))
        .scalars()
        .all()
    )
    assert len(items) == 1
    assert items[0].analysis_substeps == ["check_references"]
    assert items[0].steps == ["analyze"]


def test_reference_eval_triage_metrics_under_ceiling() -> None:
    """The eval devtool's deterministic triage metrics: the LLM-routed share stays small
    (<= 10% overall; per paper a looser bound - same-author pairs lost their deterministic
    agreement after the R6 review, so e.g. divide_conquer_combine routes more to the check)."""
    metrics = triage_metrics()
    assert metrics["items"] > 1000
    assert metrics["routed_share"] <= 0.10
    for name, counts in metrics["per_paper"].items():
        total = counts["grobid"] + counts["s2"]
        assert counts["routed_to_llm"] / total <= 0.25, name


# --- display_title ---------------------------------------------------------------------------


def test_display_title_fallbacks() -> None:
    from paperz.models.papers import Citation

    # linked with a title -> the stub title
    assert display_title(Citation(raw_title="GROBID title"), "Stub title") == "Stub title"
    # unresolved: GROBID's title
    edge = Citation(raw_title="GROBID title", raw_reference="A. Lee. GROBID title. (2021). V")
    assert display_title(edge, None) == "GROBID title"
    # unresolved, no raw_title: parsed from the raw string
    edge = Citation(raw_reference="A. Lee. A parsed title here. (2021). Venue")
    assert display_title(edge, None) == "A parsed title here"
    # authors (year)
    edge = Citation(raw_authors="A. Lee", raw_year=2021, raw_reference=None)
    assert display_title(edge, None) == "A. Lee (2021)"
    # URL host and path
    edge = Citation(raw_url="https://github.com/openai/codex", raw_reference=None)
    assert display_title(edge, None) == "github.com/openai/codex"
    # nothing known
    assert display_title(Citation(), None) is None


@pytest.mark.db
async def test_citations_api_returns_display_title(db_session: AsyncSession) -> None:
    """``GET /papers/{id}/citations`` carries the server-side ``display_title``."""
    from paperz.models.users import User

    user = User(email="r6@example.org", password_hash="x", name="R6", role="admin")
    db_session.add(user)
    await db_session.flush()
    paper = Paper(title="Citing", status="ready")
    db_session.add(paper)
    await db_session.flush()
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=None,
            raw_reference="A. Lee. Some reference title. (2021). Venue",
            sources=["grobid"],
            contexts=[],
            raw_title="Some reference title",
            raw_year=2021,
            raw_authors="A. Lee",
        )
    )
    # call the route function directly (the db_session fixture rolls the transaction back)
    from paperz.api.papers import list_citations
    from paperz.contracts.auth import AuthenticatedUser
    from paperz.contracts.domain import UserRole

    response = await list_citations(
        paper_id=paper.id,
        user=AuthenticatedUser(
            id=user.id, email=user.email, name=user.name, role=UserRole.ADMIN, via="session"
        ),
        session=db_session,
    )
    assert len(response.items) == 1
    assert response.items[0].display_title == "Some reference title"
