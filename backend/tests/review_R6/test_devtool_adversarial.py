"""Review tests (R6): the re-derivation devtool's data safety on a live-like database —
dry run writes nothing, --apply is idempotent and safe to re-run, invalid-identifier stubs
cited by another paper survive, and only the check_references sub-step is enqueued.
"""

import json
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import InMemoryBlobStore, InMemoryCacheRepo
from paperz.contracts.repos import CachedResponse
from paperz.core.http import utcnow
from paperz.devtools.reconcile_refs import run
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import PaperText
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.references import ReferenceCheck

_TEI = """\
<?xml version="1.0"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader><fileDesc><titleStmt><title type="main">Seed</title></titleStmt></fileDesc>
    <appInfo><application ident="GROBID" version="0.9.1"/></appInfo></teiHeader>
  <text><body><div><head>Body</head><p>Text.</p></div>
  <div><head>References</head>
  <listBibl>
    <biblStruct xml:id="b0"><analytic><title>A real paper about graphs</title>
      <author><persName><forename>Ann</forename><surname>Lee</surname></persName></author></analytic>
      <monogr><title>Venue</title><imprint><date when="2021"/></imprint></monogr>
      <idno type="DOI">10.1038/real</idno></biblStruct>
    <biblStruct xml:id="b1"><monogr><title>0.82 0.79 91.2</title></monogr></biblStruct>
    <biblStruct xml:id="b2"><monogr><title/>
      <idno type="DOI">&lt;0.0010.01028/35/7</idno></monogr></biblStruct>
  </listBibl></div></body></text>
</TEI>
"""


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def _seed(db_session: AsyncSession) -> tuple[Paper, InMemoryBlobStore, InMemoryCacheRepo]:
    blob_store = InMemoryBlobStore()
    key = (await blob_store.put(_TEI.encode("utf-8"), namespace="tei", ext="xml")).key
    paper = Paper(title="Citing", arxiv_id="2601.00009", status="ready")
    db_session.add(paper)
    await db_session.flush()
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key=key, grobid_version="0.9.1"))
    stub = Paper(title="Real", doi="10.1038/real", status="queued", discovered_from=paper.id)
    bad = Paper(title="Junk", doi="<0.0010.01028/35/7", status="queued", discovered_from=paper.id)
    db_session.add(stub)
    db_session.add(bad)
    await db_session.flush()
    db_session.add(Citation(citing_id=paper.id, cited_id=stub.id, sources=["s2"], contexts=[]))
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=None,
            raw_reference="0.82 0.79 91.2",
            sources=["grobid"],
            contexts=[],
        )
    )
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
    cache = InMemoryCacheRepo()
    await cache.set(
        "s2:paper:arxiv:2601.00009",
        CachedResponse(
            status=200,
            body=json.dumps(
                {
                    "source": "s2",
                    "ids": {
                        "doi": None,
                        "arxiv_id": "2601.00009",
                        "s2_id": None,
                        "pmid": None,
                        "pmcid": None,
                    },
                    "title": "Citing",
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
            ),
            content_type="application/json",
            fetched_at=utcnow(),
        ),
        ttl_s=3600.0,
    )
    return paper, blob_store, cache


async def _edges(db_session: AsyncSession, citing_id: uuid.UUID) -> list[Citation]:
    return list(
        (await db_session.execute(select(Citation).where(Citation.citing_id == citing_id)))
        .scalars()
        .all()
    )


@pytest.mark.db
async def test_dry_run_writes_nothing_even_with_pending_changes(
    db_session: AsyncSession,
) -> None:
    paper, blob_store, cache = await _seed(db_session)
    # the dry run executes the apply path inside a transaction the caller rolls back (the CLI
    # does exactly this), so its counts are the actual changes and nothing persists
    sp = await db_session.begin_nested()
    report = await run(db_session, blob_store, cache, apply=False)
    await sp.rollback()
    assert report.artifacts_dropped >= 1 and report.invalid_stubs_deleted == 1
    # nothing written
    assert len(await _edges(db_session, paper.id)) == 3
    assert (
        await db_session.execute(select(Paper).where(Paper.doi == "<0.0010.01028/35/7"))
    ).scalar_one_or_none() is not None
    assert (
        await db_session.execute(select(ReferenceCheck).where(ReferenceCheck.citing_id == paper.id))
    ).scalars().all() == []
    assert (
        await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id))
    ).scalars().all() == []


@pytest.mark.db
async def test_apply_is_idempotent_and_safe_to_rerun(db_session: AsyncSession) -> None:
    paper, blob_store, cache = await _seed(db_session)
    await run(db_session, blob_store, cache, apply=True)
    edges1 = await _edges(db_session, paper.id)
    assert len(edges1) == 1 and edges1[0].cited_id is not None
    assert (
        await db_session.execute(select(Paper).where(Paper.doi == "<0.0010.01028/35/7"))
    ).scalar_one_or_none() is None
    # re-run after a (simulated) partial success
    await run(db_session, blob_store, cache, apply=True)
    edges2 = await _edges(db_session, paper.id)
    assert [(e.id, e.cited_id, e.raw_reference) for e in edges2] == [
        (e.id, e.cited_id, e.raw_reference) for e in edges1
    ]
    items2 = (
        (await db_session.execute(select(QueueItem).where(QueueItem.paper_id == paper.id)))
        .scalars()
        .all()
    )
    # at most one open item (the enqueuer's partial unique index), never duplicates
    assert len(items2) <= 1
    for item in items2:
        assert item.analysis_substeps == ["check_references"]
        assert item.steps == ["analyze"]


@pytest.mark.db
async def test_invalid_stub_cited_by_another_paper_survives_apply(
    db_session: AsyncSession,
) -> None:
    paper, blob_store, cache = await _seed(db_session)
    other = Paper(title="Other citing", status="ready")
    db_session.add(other)
    await db_session.flush()
    bad = (
        await db_session.execute(select(Paper).where(Paper.doi == "<0.0010.01028/35/7"))
    ).scalar_one()
    db_session.add(Citation(citing_id=other.id, cited_id=bad.id, sources=["grobid"], contexts=[]))
    await db_session.flush()
    await run(db_session, blob_store, cache, apply=True, paper_id=paper.id)
    assert (
        await db_session.execute(select(Paper).where(Paper.id == bad.id))
    ).scalar_one_or_none() is not None, "a stub cited by another paper must survive"


@pytest.mark.db
async def test_unparsed_paper_is_skipped(db_session: AsyncSession) -> None:
    paper = Paper(title="No parse", status="ready")
    db_session.add(paper)
    await db_session.flush()
    blob_store = InMemoryBlobStore()
    report = await run(db_session, blob_store, InMemoryCacheRepo(), apply=True, paper_id=paper.id)
    assert report.papers_scanned == 0
