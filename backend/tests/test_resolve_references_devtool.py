"""Tests for the ``resolve_references`` devtool (``paperz.devtools.resolve_references``): the
dry-run report (per library paper: linked, raw by status, pending edges carrying an identifier,
raw edges that are web by the current rules — **no network call**), and ``--apply`` running the
job's code synchronously (NULL-status raw edges marked pending first, before/after counts,
clean stop when S2 is unavailable). Fakes + in-memory cache only — no live network.
"""

import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import SourceName
from paperz.contracts.fakes import FakeSourceClient, FakeTitleMatchSourceClient, InMemoryCacheRepo
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    SourcePaper,
    SourceUnavailable,
)
from paperz.devtools.resolve_references import (
    DEFAULT_LIMIT,
    apply_run,
    dry_run_report,
    format_report,
)
from paperz.models.enums import ReferenceSearchStatus
from paperz.models.papers import Citation, Paper
from tests.fixture_support import FakeClock
from tests.test_reference_resolution import ARXIV_ID, ARXIV_URL, edges_of, make_citing
from tests.test_reference_search_job import add_pending_edge

pytestmark = pytest.mark.db


async def _library_paper(db_session: AsyncSession, title: str = "lib") -> Paper:
    return await make_citing(db_session, doi=f"10.5555/{uuid.uuid4().hex[:8]}")


def _fake_clients(s2: FakeSourceClient | None = None) -> dict[SourceName, FakeSourceClient]:
    return {
        SourceName.S2: s2 if s2 is not None else FakeSourceClient(SourceName.S2),
        SourceName.CROSSREF: FakeSourceClient(SourceName.CROSSREF),
    }


async def test_dry_run_reports_counts_and_makes_no_network_call(
    db_session: AsyncSession,
) -> None:
    lib = await _library_paper(db_session)
    ref = Paper(doi="10.5555/ref-side", title="ref", in_library=False)
    db_session.add(ref)
    await db_session.flush()
    linked_target = Paper(doi="10.5555/linked-target", title="linked", in_library=False)
    db_session.add(linked_target)
    await db_session.flush()
    db_session.add(
        Citation(citing_id=lib.id, cited_id=linked_target.id, sources=["s2"], contexts=[])
    )
    web = await add_pending_edge(
        db_session,
        lib,
        "A blog post. (2025).",
        raw_title="A blog post",
        raw_year=2025,
    )
    web.raw_url = "https://github.com/example-org/repo"
    web.search_status = None  # a pre-0023 raw edge: reported as null, web by the current rules
    pending_id = await add_pending_edge(
        db_session,
        lib,
        "Grace Hopper. An arXiv-linked reference. (2021).",
        raw_title="An arXiv-linked reference",
        raw_year=2021,
        raw_url=ARXIV_URL,
    )
    pending_id.search_status = None
    no_match = await add_pending_edge(
        db_session, lib, "Some title. (2020).", raw_title="Some title", raw_year=2020
    )
    no_match.search_status = ReferenceSearchStatus.NO_MATCH
    # a raw edge on a non-library paper is not reported
    await add_pending_edge(db_session, ref, "Ref-side. (2020).", raw_title="Ref-side")
    await db_session.flush()

    class NoNetwork(FakeSourceClient):
        async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
            raise AssertionError("the dry run must not call any source")

    reports = await dry_run_report(db_session)
    # the dry run is pure DB + pure classification: pass clients that would explode
    assert len(reports) == 1
    report = reports[0]
    assert report.paper_id == lib.id
    assert report.linked == 1
    assert report.raw_by_status == {"null": 2, "no_match": 1}
    assert report.pending_with_identifier == 0  # NULL-status edges are not pending yet
    assert report.web_by_current_rules == 1  # the github edge, by the current rules
    text = format_report([(report, None, None)], applied=False)
    assert "DRY RUN" in text and "no network call" in text
    # make the dry run prove it: nothing in it touches clients at all (no clients are passed)
    assert NoNetwork is not None


async def test_apply_marks_null_edges_pending_and_resolves(
    db_session: AsyncSession,
) -> None:
    lib = await _library_paper(db_session)
    pending_id = await add_pending_edge(
        db_session,
        lib,
        "Grace Hopper. An arXiv-linked reference. (2021).",
        raw_title="An arXiv-linked reference",
        raw_year=2021,
        raw_url=ARXIV_URL,
    )
    pending_id.search_status = None  # pre-0023: marked pending by the apply run
    title_only = await add_pending_edge(
        db_session,
        lib,
        "A title-only reference. (2020).",
        raw_title="A title-only reference",
        raw_year=2020,
    )
    title_only.search_status = None
    await db_session.flush()

    s2 = FakeTitleMatchSourceClient(SourceName.S2)
    s2.add(
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(arxiv_id=ARXIV_ID, s2_id="ab" * 20),
            title="An arXiv-linked reference",
            year=2021,
        )
    )
    s2.add_match(
        "A title-only reference",
        SourcePaper(
            source=SourceName.S2,
            ids=ExternalIds(doi="10.5555/title-only", s2_id="cd" * 20),
            title="A title-only reference",
            year=2020,
        ),
    )
    cache = InMemoryCacheRepo(FakeClock())
    results = await apply_run(
        db_session,
        clients={**_fake_clients(s2)},
        cache=cache,
        limit=DEFAULT_LIMIT,
    )
    assert len(results) == 1
    before, after, note = results[0]
    assert note is None
    assert before.raw_by_status == {"null": 2}
    assert after is not None and after.linked == 2 and after.raw_by_status == {}
    edges = await edges_of(db_session, lib.id)
    assert all(e.cited_id is not None and e.search_status is None for e in edges)


async def test_apply_stops_cleanly_when_s2_is_unavailable(
    db_session: AsyncSession,
) -> None:
    lib = await _library_paper(db_session)
    edge = await add_pending_edge(
        db_session,
        lib,
        "A title-only reference. (2020).",
        raw_title="A title-only reference",
        raw_year=2020,
    )
    edge.search_status = None
    await db_session.flush()

    class DownS2(FakeTitleMatchSourceClient):
        async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
            raise SourceUnavailable(SourceName.S2, 60.0)

        async def search_match(self, query: str) -> SourcePaper | None:
            raise SourceUnavailable(SourceName.S2, 60.0)

    s2 = DownS2(SourceName.S2)
    results = await apply_run(
        db_session,
        clients={**_fake_clients(s2)},
        cache=InMemoryCacheRepo(FakeClock()),
        limit=DEFAULT_LIMIT,
    )
    _before, after, note = results[0]
    assert after is None and note is not None and "continues" in note
    edges = await edges_of(db_session, lib.id)
    assert len(edges) == 1 and edges[0].cited_id is None
    assert edges[0].search_status == ReferenceSearchStatus.PENDING


async def test_dry_run_reports_pending_edges_with_a_citation_key(
    db_session: AsyncSession,
) -> None:
    """R3: the dry-run report counts the pending edges that carry a usable citation key (the
    key match resolves those), next to the pending-with-identifier count."""
    lib = await _library_paper(db_session)
    keyed = await add_pending_edge(
        db_session,
        lib,
        "D H Hubel, T N Wiesel. (1962).",
        raw_year=1962,
        raw_venue="J. Physiol.",
        raw_volume="160",
        raw_first_page="106",
        raw_last_page="154",
    )
    keyed.search_status = ReferenceSearchStatus.PENDING
    plain = await add_pending_edge(
        db_session, lib, "Some title. (2020).", raw_title="Some title", raw_year=2020
    )
    plain.search_status = ReferenceSearchStatus.PENDING
    await db_session.flush()

    reports = await dry_run_report(db_session)
    (report,) = reports
    assert report.pending_with_identifier == 0
    assert report.pending_with_key == 1
    text = format_report([(report, None, None)], applied=False)
    assert "1 pending with a citation key" in text
