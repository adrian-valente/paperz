"""Tests for a ``different_work`` on a ``pair_mismatch`` removes the Semantic Scholar link only
when the candidate is junk - the model's ``implausible_candidate`` basis, confirmed by a generic
title (at most two words) and no arXiv id ("Anomaly" for the opencode repository). The S2 edge is
then folded into the written reference's edge: one written reference, one edge, contexts and
classifications (human rows included) kept. A specific work stays linked. The split reuses the
check's own raw edge instead of creating a duplicate, and ``reapply_reference_checks`` applies
these rules to decisions already taken, idempotently.
"""

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ClassificationSource
from paperz.contracts.references import ReferenceCheckKind, ReferenceCheckVerdict
from paperz.devtools.reapply_reference_checks import run as reapply_run
from paperz.llm.defaults import ensure_defaults
from paperz.models.analysis import CitationClassification, CitationType
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.references.apply import apply_verdict, is_junk_candidate
from paperz.references.checks import record_check
from paperz.references.written import generic_candidate_title


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


# --- pure -----------------------------------------------------------------------------------


def test_generic_candidate_title() -> None:
    for title in ("Anomaly", "Google", "Cursor", "SIGNATURE VERIFICATION", "Together."):
        assert generic_candidate_title(title), title
    specific: tuple[str | None, ...] = (
        "GPT-4 Technical Report",
        "The Llama 3 Herd of Models",
        "Perceiver IO: A General Architecture for Structured Inputs & Outputs",
        "The encyclopedia of language and linguistics",
        "",
        None,
        "...",
    )
    for other in specific:
        assert not generic_candidate_title(other), other


def test_is_junk_candidate_needs_basis_generic_title_and_no_arxiv() -> None:
    anomaly = {"title": "Anomaly", "ids": {"doi": "10.1007/978-3-319-78262-1_300025"}}
    assert is_junk_candidate("implausible_candidate", anomaly)
    for basis in (None, "none", "contradicting_written_entry", "bogus"):
        assert not is_junk_candidate(basis, anomaly), basis
    assert not is_junk_candidate(
        "implausible_candidate", {"title": "GPT-4 Technical Report", "ids": {}}
    )
    assert not is_junk_candidate(
        "implausible_candidate", {"title": "Llama 2", "ids": {"arxiv": "2307.09288"}}
    )


# --- database -------------------------------------------------------------------------------


_OPENCODE = {
    "title": "The open source AI coding agent",
    "authors": ["Anomaly", "Opencode"],
    "year": 2025,
    "url": "https://github.com/anomalyco/opencode",
    "ids": {},
    "raw": "Anomaly and Opencode. The open source AI coding agent. https://github.com/anomalyco/opencode",
    "source": "grobid",
    "grobid_key": "grobid:b6",
}
_ANOMALY = {
    "title": "Anomaly",
    "year": 2020,
    "ids": {"doi": "10.1007/978-3-319-78262-1_300025"},
    "source": "s2",
}


async def _paper(session: AsyncSession, title: str = "Freehand") -> Paper:
    paper = Paper(title=title)
    session.add(paper)
    await session.flush()
    return paper


async def _split_pair(
    session: AsyncSession,
    citing: Paper,
    *,
    candidate: dict[str, Any] = _ANOMALY,
    stub_title: str = "Anomaly",
    check_on_raw_edge: bool = False,
) -> tuple[ReferenceCheck, Citation, Paper]:
    """A linked S2 edge to a never-processed stub, plus the pending pair_mismatch about it
    (pointing at the S2 edge, or at the written raw edge when ``check_on_raw_edge``)."""
    stub = Paper(
        title=stub_title, doi=(candidate.get("ids") or {}).get("doi"), status="unprocessed"
    )
    stub.discovered_from = citing.id
    session.add(stub)
    await session.flush()
    s2_edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    session.add(s2_edge)
    await session.flush()
    target = s2_edge
    if check_on_raw_edge:
        target = Citation(
            citing_id=citing.id,
            cited_id=None,
            sources=["grobid"],
            contexts=[],
            raw_reference=_OPENCODE["raw"],
            raw_title=_OPENCODE["title"],
        )
        session.add(target)
        await session.flush()
    row = await record_check(
        session,
        citing_id=citing.id,
        item_key="s2:21",
        kind=ReferenceCheckKind.PAIR_MISMATCH,
        reference_json=_OPENCODE,
        candidate_json=candidate,
        citation_id=target.id,
    )
    assert row is not None
    return row, s2_edge, stub


async def _decide(session: AsyncSession, row: ReferenceCheck, basis: str | None) -> Any:
    return await apply_verdict(
        session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis=basis,
        work_kind="software",
        confidence=0.9,
        reason="fake",
        model="fake",
        prompt_version="test",
    )


async def _edges(session: AsyncSession, citing: Paper) -> list[Citation]:
    return list(
        (await session.execute(select(Citation).where(Citation.citing_id == citing.id)))
        .scalars()
        .all()
    )


@pytest.mark.db
async def test_junk_candidate_is_folded_into_the_written_reference(
    db_session: AsyncSession,
) -> None:
    citing = await _paper(db_session)
    row, s2_edge, stub = await _split_pair(db_session, citing)
    types = (await db_session.execute(select(CitationType))).scalars().all()
    human = CitationClassification(
        citation_id=s2_edge.id,
        citation_type_id=types[0].id,
        confidence=1.0,
        rationale="human",
        source=ClassificationSource.HUMAN,
    )
    db_session.add(human)
    await db_session.flush()
    s2_edge_id, stub_id = s2_edge.id, stub.id

    result = await _decide(db_session, row, "implausible_candidate")

    assert result.split and result.unlinked and result.stub_deleted == stub_id
    edges = await _edges(db_session, citing)
    assert len(edges) == 1
    written = edges[0]
    assert written.id != s2_edge_id and written.cited_id is None
    assert written.raw_title == "The open source AI coding agent"
    assert written.raw_url == "https://github.com/anomalyco/opencode"
    assert written.raw_year == 2025  # none of the S2 record's data (2020) leaks in
    assert row.citation_id == written.id
    assert await db_session.get(Paper, stub_id) is None
    await db_session.refresh(human)
    assert human.citation_id == written.id  # the human citation type moved over


@pytest.mark.db
@pytest.mark.parametrize("basis", [None, "none", "contradicting_written_entry"])
async def test_split_without_implausible_basis_keeps_the_link(
    db_session: AsyncSession, basis: str | None
) -> None:
    citing = await _paper(db_session)
    row, s2_edge, stub = await _split_pair(db_session, citing)
    result = await _decide(db_session, row, basis)
    assert result.split and not result.unlinked
    await db_session.refresh(s2_edge)
    assert s2_edge.cited_id == stub.id
    assert len(await _edges(db_session, citing)) == 2  # S2 link + the written reference


@pytest.mark.db
@pytest.mark.parametrize(
    "candidate",
    [
        {"title": "GPT-4 Technical Report", "year": 2023, "ids": {"doi": "10.1038/gpt4"}},
        {"title": "Llama 2", "year": 2023, "ids": {"doi": "10.1038/llama2", "arxiv": "2307.09288"}},
    ],
)
async def test_specific_candidate_stays_linked_even_when_called_implausible(
    db_session: AsyncSession, candidate: dict[str, Any]
) -> None:
    citing = await _paper(db_session)
    row, s2_edge, stub = await _split_pair(
        db_session, citing, candidate=candidate, stub_title=candidate["title"]
    )
    result = await _decide(db_session, row, "implausible_candidate")
    assert result.split and not result.unlinked
    await db_session.refresh(s2_edge)
    assert s2_edge.cited_id == stub.id


@pytest.mark.db
async def test_stub_cited_by_another_paper_is_kept(db_session: AsyncSession) -> None:
    citing = await _paper(db_session)
    other = await _paper(db_session, "Another paper citing Anomaly")
    row, _s2_edge, stub = await _split_pair(db_session, citing)
    db_session.add(Citation(citing_id=other.id, cited_id=stub.id, sources=["s2"], contexts=[]))
    await db_session.flush()
    result = await _decide(db_session, row, "implausible_candidate")
    assert result.unlinked and result.stub_kept == stub.id and result.stub_deleted is None
    assert await db_session.get(Paper, stub.id) is not None
    assert all(e.cited_id is None for e in await _edges(db_session, citing))


@pytest.mark.db
async def test_split_on_the_raw_edge_never_duplicates_it(db_session: AsyncSession) -> None:
    """The check points at the written raw edge: the split reuses it (the R6b code created a
    second raw edge for the same reference)."""
    citing = await _paper(db_session)
    row, s2_edge, stub = await _split_pair(db_session, citing, check_on_raw_edge=True)
    result = await _decide(db_session, row, "none")
    assert result.split and result.merged_raw_edge is None
    edges = await _edges(db_session, citing)
    assert len([e for e in edges if e.cited_id is None]) == 1
    await db_session.refresh(s2_edge)
    assert s2_edge.cited_id == stub.id


@pytest.mark.db
async def test_reapply_devtool_fixes_decided_splits_and_is_idempotent(
    db_session: AsyncSession,
) -> None:
    """Decisions taken under the R6c rules (the S2 link kept, a duplicated written edge) are
    fixed by ``reapply_reference_checks`` without touching the decisions; a second run is a
    no-op."""
    citing = await _paper(db_session)
    row, _s2_edge, stub = await _split_pair(db_session, citing)
    # the state left by the R6c split: decided, S2 link kept, written raw edge created
    row.state = "decided"
    row.verdict = ReferenceCheckVerdict.DIFFERENT_WORK.value
    row.basis = "implausible_candidate"
    db_session.add(
        Citation(
            citing_id=citing.id,
            cited_id=None,
            sources=["grobid"],
            contexts=[],
            raw_reference=_OPENCODE["raw"],
            raw_title=_OPENCODE["title"],
        )
    )
    # a second paper whose split duplicated its written edge (check on the raw edge)
    other = await _paper(db_session, "On Layer Normalization")
    row2, _s2_edge2, stub2 = await _split_pair(
        db_session,
        other,
        candidate={"title": "The Third PASCAL RTE Challenge", "ids": {"doi": "10.1/rte3"}},
        stub_title="The Third PASCAL RTE Challenge",
        check_on_raw_edge=True,
    )
    row2.state = "decided"
    row2.verdict = ReferenceCheckVerdict.DIFFERENT_WORK.value
    row2.basis = "contradicting_written_entry"
    db_session.add(
        Citation(
            citing_id=other.id,
            cited_id=None,
            sources=["grobid"],
            contexts=[],
            raw_reference=_OPENCODE["raw"],
            raw_title=_OPENCODE["title"],
        )
    )
    await db_session.flush()
    stub_id = stub.id

    report = await reapply_run(db_session, apply=True)
    assert report.links_removed == 1 and report.stubs_deleted == 1
    assert report.duplicates_merged == 1  # the duplicate of the second paper
    assert [e.cited_id for e in await _edges(db_session, citing)] == [None]
    assert await db_session.get(Paper, stub_id) is None
    other_edges = await _edges(db_session, other)
    assert len([e for e in other_edges if e.cited_id is None]) == 1
    assert any(e.cited_id == stub2.id for e in other_edges)  # a specific work stays linked
    assert row.verdict == "different_work" and row.basis == "implausible_candidate"

    again = await reapply_run(db_session, apply=True)
    assert again.links_removed == 0 and again.duplicates_merged == 0
    assert again.changes == []


async def _decided_title_only_split(
    session: AsyncSession,
    citing: Paper,
    *,
    candidate: dict[str, Any],
    basis: str,
    with_written_edge: bool,
) -> tuple[ReferenceCheck, Citation]:
    """A decided split whose written payload has a title but no raw string (the written raw edge,
    when present, carries only ``raw_title``)."""
    payload = {"title": "Scaling vision transformers", "year": 2022, "ids": {}, "source": "grobid"}
    row, s2_edge, _stub = await _split_pair(
        session, citing, candidate=candidate, stub_title=candidate["title"]
    )
    row.reference_json = payload
    row.state = "decided"
    row.verdict = ReferenceCheckVerdict.DIFFERENT_WORK.value
    row.basis = basis
    if with_written_edge:
        session.add(
            Citation(
                citing_id=citing.id,
                cited_id=None,
                sources=["grobid"],
                contexts=[],
                raw_title="Scaling Vision Transformers",
                raw_year=2022,
            )
        )
    await session.flush()
    return row, s2_edge


@pytest.mark.db
async def test_reapply_finds_title_only_written_edges_and_never_creates_edges(
    db_session: AsyncSession,
) -> None:
    """The live rehearsal: a payload without a raw string was not found again by its title, so
    each re-apply created another written edge. Now it is found by its raw_title, and the
    re-apply path never creates an edge."""
    citing = await _paper(db_session)
    await _decided_title_only_split(
        db_session,
        citing,
        candidate={"title": "Scaling Vision Transformers", "ids": {"doi": "10.1/vit"}},
        basis="contradicting_written_entry",
        with_written_edge=True,
    )
    other = await _paper(db_session, "No written edge left")
    await _decided_title_only_split(
        db_session,
        other,
        candidate={"title": "A completely specific different work", "ids": {"doi": "10.1/x"}},
        basis="none",
        with_written_edge=False,
    )
    before = len(await _edges(db_session, citing)) + len(await _edges(db_session, other))
    for _ in range(2):
        report = await reapply_run(db_session, apply=True)
        assert report.changes == []
    after = len(await _edges(db_session, citing)) + len(await _edges(db_session, other))
    assert after == before


@pytest.mark.db
async def test_reapply_unlinks_a_junk_edge_in_place_when_no_written_edge_exists(
    db_session: AsyncSession,
) -> None:
    citing = await _paper(db_session)
    row, s2_edge = await _decided_title_only_split(
        db_session,
        citing,
        candidate=_ANOMALY,
        basis="implausible_candidate",
        with_written_edge=False,
    )
    report = await reapply_run(db_session, apply=True)
    assert report.links_removed == 1 and report.duplicates_merged == 0
    edges = await _edges(db_session, citing)
    assert [e.id for e in edges] == [s2_edge.id]
    assert edges[0].cited_id is None and edges[0].raw_title == "Scaling vision transformers"
    assert row.citation_id == s2_edge.id
    again = await reapply_run(db_session, apply=True)
    assert again.changes == []


@pytest.mark.db
async def test_reapply_finds_a_title_less_written_edge_by_its_url(
    db_session: AsyncSession,
) -> None:
    """Cursor CLI (written as a venue and a URL, no title) linked by S2 to a 2009 chapter
    "Cursor": the junk link folds into the written edge found by its URL - one edge left."""
    citing = await _paper(db_session, "Agents' Last Exam")
    row, s2_edge, _stub = await _split_pair(
        db_session,
        citing,
        candidate={"title": "Cursor", "year": 2009, "ids": {"doi": "10.1007/cursor"}},
        stub_title="Cursor",
    )
    row.reference_json = {
        "year": 2025,
        "venue": "Cursor. Cursor cli",
        "url": "https://cursor.com/en-US/cli",
        "ids": {},
        "source": "grobid",
    }
    row.state = "decided"
    row.verdict = ReferenceCheckVerdict.DIFFERENT_WORK.value
    row.basis = "implausible_candidate"
    written = Citation(
        citing_id=citing.id,
        cited_id=None,
        sources=["grobid"],
        contexts=[],
        raw_venue="Cursor. Cursor cli",
        raw_url="https://cursor.com/en-US/cli",
    )
    db_session.add(written)
    await db_session.flush()
    s2_edge_id = s2_edge.id
    report = await reapply_run(db_session, apply=True)
    assert report.links_removed == 1
    edges = await _edges(db_session, citing)
    assert [e.id for e in edges] == [written.id] and s2_edge_id != written.id
