"""Tests for the ``backfill_reference_details`` devtool: for every parsed library paper it
re-reads the stored TEI from the blob store (**no GROBID, no network, no LLM**) and fills the
``raw_volume`` / ``raw_first_page`` / ``raw_last_page`` columns (migration 0024) on the matching
raw edges, creates the raw edges the old triage dropped, and marks ``pending`` the edges that
gained a usable citation key. The dry run runs the same code and is rolled back by the caller.
db tests; an in-memory blob store holds the synthetic TEI.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.fakes import InMemoryBlobStore
from paperz.devtools.backfill_reference_details import format_report, run
from paperz.models.analysis import PaperText
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from paperz.models.queue import QueueItem
from paperz.models.references import ReferenceCheck
from paperz.pipeline.steps.parse import TEI_EXT, TEI_NAMESPACE
from tests.test_reference_resolution import make_citing

pytestmark = pytest.mark.db

#: A PNAS-style stored TEI: two title-less journal references with ``biblScope`` details — b0
#: (two authors, kept by the old triage, stored as a raw edge without the detail columns) and
#: b1 (the Martin 1988 case: a single four-token author, dropped by the old triage) — plus b2, a
#: titled reference with no raw edge (as when S2's pairing or an LLM check already handled it):
#: re-applying it without S2's list would create a raw edge, which the backfill discards.
STORED_TEI = """<TEI xmlns="http://www.tei-c.org/ns/1.0">
<teiHeader><fileDesc><titleStmt>
  <title type="main">Citing paper</title></titleStmt></fileDesc></teiHeader>
<text><body><div><head>1 Intro</head><p><s>We cite them <ref type="bibr" target="#b0">[1]</ref>
and <ref type="bibr" target="#b1">[2]</ref>.</s></p></div></body>
<back><listBibl>
<biblStruct xml:id="b0">
  <analytic><title level="a" type="main"></title>
    <author><persName><forename type="first">D H</forename>
      <surname>Hubel</surname></persName></author>
    <author><persName><forename type="first">T N</forename>
      <surname>Wiesel</surname></persName></author>
  </analytic>
  <monogr><title level="j">J. Physiol.</title>
    <imprint><date type="published" when="1962">1962</date>
      <biblScope unit="volume">160</biblScope>
      <biblScope unit="page" from="106" to="154">106-154</biblScope>
    </imprint>
  </monogr>
</biblStruct>
<biblStruct xml:id="b1">
  <analytic><title level="a" type="main"></title>
    <author><persName><forename type="first">K A C</forename>
      <surname>Martin</surname></persName></author>
  </analytic>
  <monogr><title level="j">Q. J. Exp. Physiol.</title>
    <imprint><date type="published" when="1988">1988</date>
      <biblScope unit="volume">73</biblScope>
      <biblScope unit="page" from="637" to="702">637-702</biblScope>
    </imprint>
  </monogr>
</biblStruct>
<biblStruct xml:id="b2">
  <analytic><title level="a" type="main">A reference the reconciliation already handled</title>
    <author><persName><forename type="first">A</forename>
      <surname>Author</surname></persName></author>
    <author><persName><forename type="first">B</forename>
      <surname>Other</surname></persName></author>
  </analytic>
  <monogr><title level="j">Journal of Examples</title>
    <imprint><date type="published" when="2001">2001</date></imprint>
  </monogr>
</biblStruct>
</listBibl></back>
</text></TEI>"""


async def _parsed_library_paper(db_session: AsyncSession, blob_store: InMemoryBlobStore) -> Paper:
    paper = await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    blob = await blob_store.put(STORED_TEI.encode(), namespace=TEI_NAMESPACE, ext=TEI_EXT)
    db_session.add(PaperText(paper_id=paper.id, tei_storage_key=blob.key))
    # the pre-R3 raw edge of b0: synthesized without the volume/pages tail, columns NULL,
    # classified not_searchable (no plausible title)
    db_session.add(
        Citation(
            citing_id=paper.id,
            cited_id=None,
            raw_reference="D H Hubel, T N Wiesel. (1962). J. Physiol.",
            sources=["grobid"],
            contexts=[],
            raw_title=None,
            raw_year=1962,
            raw_authors="D. H. Hubel, T. N. Wiesel",
            raw_venue="J. Physiol.",
            raw_volume=None,
            raw_first_page=None,
            raw_last_page=None,
            search_status=ReferenceSearchStatus.NOT_SEARCHABLE,
        )
    )
    await db_session.flush()
    return paper


async def _edges_of(db_session: AsyncSession, paper_id: uuid.UUID) -> list[Citation]:
    return list(
        (await db_session.execute(select(Citation).where(Citation.citing_id == paper_id)))
        .scalars()
        .all()
    )


async def test_backfill_fills_details_creates_dropped_edges_and_sets_pending(
    db_session: AsyncSession,
) -> None:
    blob_store = InMemoryBlobStore()
    paper = await _parsed_library_paper(db_session, blob_store)
    paper_id = paper.id

    report = await run(db_session, blob_store, apply=True)
    await db_session.flush()

    assert report.papers_scanned == 1 and report.papers_changed == 1
    (paper_report,) = report.papers
    assert paper_report.references == 3
    assert paper_report.details_filled == 1  # the existing b0 edge gained the columns
    assert paper_report.raw_edges_created == 1  # the Martin edge the old triage dropped
    assert paper_report.created_discarded == 1  # b2: already handled, not re-created
    assert paper_report.set_pending == 2  # both edges gained a usable citation key

    edges = await _edges_of(db_session, paper_id)
    assert len(edges) == 2  # Hubel and Martin; no edge for b2
    assert not any("already handled" in (e.raw_reference or "") for e in edges)
    by_raw = {e.raw_reference: e for e in edges}
    hubel = by_raw["D H Hubel, T N Wiesel. (1962). J. Physiol."]
    assert hubel.raw_volume == "160"
    assert hubel.raw_first_page == "106" and hubel.raw_last_page == "154"
    assert hubel.search_status == ReferenceSearchStatus.PENDING
    martin = by_raw["K A C Martin. (1988). Q. J. Exp. Physiol. 73, 637\u2013702"]
    assert martin.raw_volume == "73"
    assert martin.raw_first_page == "637" and martin.raw_last_page == "702"
    assert martin.search_status == ReferenceSearchStatus.PENDING
    assert martin.raw_title is None and "grobid" in martin.sources

    # nothing was enqueued and no reference check was recorded
    assert (await db_session.execute(select(ReferenceCheck))).scalars().all() == []
    assert (await db_session.execute(select(QueueItem))).scalars().all() == []

    text = format_report(report)
    assert "APPLY" in text and "1 changed" in text


async def test_backfill_dry_run_changes_nothing(db_session: AsyncSession) -> None:
    """The dry run runs the same code but the caller rolls back: the report counts the actual
    changes, nothing is written."""
    blob_store = InMemoryBlobStore()
    paper = await _parsed_library_paper(db_session, blob_store)
    paper_id = paper.id

    # the dry run executes inside a savepoint the caller rolls back, exactly like the CLI
    savepoint = await db_session.begin_nested()
    report = await run(db_session, blob_store, apply=False)
    await savepoint.rollback()

    (paper_report,) = report.papers
    assert paper_report.details_filled == 1 and paper_report.raw_edges_created == 1
    assert paper_report.created_discarded == 1
    edges = await _edges_of(db_session, paper_id)
    assert len(edges) == 1  # only the pre-existing edge; the Martin edge was not written
    (edge,) = edges
    assert edge.raw_volume is None and edge.search_status == ReferenceSearchStatus.NOT_SEARCHABLE
    text = format_report(report)
    assert "DRY RUN" in text and "rolled-back transaction" in text


async def test_backfill_skips_papers_without_stored_tei(db_session: AsyncSession) -> None:
    blob_store = InMemoryBlobStore()
    await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")
    await db_session.flush()
    report = await run(db_session, blob_store, apply=True)
    assert report.papers_scanned == 0  # no PaperText row: not scanned
    assert report.papers == []
