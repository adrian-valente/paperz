"""Tests for a ``link_check`` ``different_work`` unlinks the S2 edge only with positive
evidence - the model-stated ``basis`` must be allowed
(:func:`paperz.contracts.references.basis_allows_unlink`) and a
``contradicting_written_entry`` basis additionally requires the payload's best written entry
to be a **strong title match** of the candidate (:func:`paperz.references.written.
strong_title_match`, the guard in :mod:`paperz.references.apply`). When a link_check does
unlink, only the strong-match written entry's raw edge is folded in - an unrelated nearest
entry is never folded in or copied onto the unlinked edge.

Pure tests cover the guard helpers and the fixture sets' keep-item payload report (the private
benchmark and the public invented cases); database tests run synthetic ``link_check`` rows
through :func:`paperz.references.apply.apply_verdict`.
"""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.references import (
    DifferentWorkBasis,
    ReferenceCheckKind,
    ReferenceCheckState,
    ReferenceCheckVerdict,
    basis_allows_unlink,
)
from paperz.devtools.reference_eval import keep_link_payload_report
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.references.apply import apply_verdict
from paperz.references.checks import record_check
from paperz.references.written import STRONG_TITLE_SIMILARITY, strong_title_match


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


# --- pure: the basis enum, the guard helper and the strong title match -------------------------


def test_basis_allows_unlink() -> None:
    assert basis_allows_unlink(DifferentWorkBasis.IMPLAUSIBLE_CANDIDATE)
    assert basis_allows_unlink(DifferentWorkBasis.CONTRADICTING_WRITTEN_ENTRY)
    assert basis_allows_unlink("implausible_candidate")
    assert not basis_allows_unlink(DifferentWorkBasis.NONE)
    assert not basis_allows_unlink(None)
    assert not basis_allows_unlink("bogus")


def test_strong_title_match() -> None:
    # article variants and exact equality (case/punctuation-insensitive)
    assert strong_title_match("The bitter lesson", "A bitter lesson.")
    assert strong_title_match("A multigrid tutorial", "A Multigrid Tutorial")
    assert strong_title_match(
        "Deep residual learning for image recognition",
        "Deep Residual Learning for Image Recognition!",
    )
    # clearly below the threshold are not strong matches
    assert not strong_title_match(
        "Training language models to follow instructions with human feedback",
        "Long Short-Term Memory",
    )
    assert not strong_title_match("Root mean square layer normalization", "Layer Normalization")
    assert not strong_title_match(None, "Layer Normalization")
    assert not strong_title_match("Layer Normalization", None)
    assert not strong_title_match("", "Layer Normalization")
    assert STRONG_TITLE_SIMILARITY == 0.9  # the scorer's top title tier


#: The R6c keep cases of each fixture set: (set_name, total, papers) - every ``correct_link``
#: label routed as a link_check is routed with a payload that does NOT present the written entry
#: as a strong title match of the candidate.
KEEP_LINK_PARAMS = [
    pytest.param(
        "cases",
        2,
        {"keep_links"},
        id="cases",
    ),
    pytest.param(
        "eval",
        4,
        {"llama", "resnet", "altclip", "laurel"},
        id="eval",
        marks=pytest.mark.private_fixtures,
    ),
]


@pytest.mark.parametrize("set_name,total,papers", KEEP_LINK_PARAMS)
def test_keep_link_payload_report_all_ok(set_name: str, total: int, papers: set[str]) -> None:
    """The R6c keep cases (eval: llama/resnet/altclip/laurel; cases: keep_links): every
    ``correct_link`` label routed as a link_check is routed with a payload that does NOT
    present the written entry as a strong title match of the candidate."""
    from tests.reference_reconciliation_support import set_by_name

    report = keep_link_payload_report(set_by_name(set_name).dir)
    assert report["total"] == total
    assert report["ok"], [r for r in report["items"] if not r["ok"]]
    assert {r["paper"] for r in report["items"]} == papers


# --- database: the apply rule per basis ---------------------------------------------------------


async def _paper(session: AsyncSession, title: str = "Citing paper", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


async def _link_check(
    session: AsyncSession,
    citing: Paper,
    *,
    reference: dict[str, Any],
    candidate: dict[str, Any],
    stub_title: str,
    stub_doi: str = "10.1038/stub",
) -> tuple[ReferenceCheck, Citation, Paper]:
    """A linked S2 edge to a stub plus the pending link_check row about it."""
    stub = Paper(title=stub_title, doi=stub_doi, status="unprocessed")
    stub.discovered_from = citing.id
    session.add(stub)
    await session.flush()
    edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    session.add(edge)
    await session.flush()
    row = await record_check(
        session,
        citing_id=citing.id,
        item_key="s2:7",
        kind=ReferenceCheckKind.LINK_CHECK,
        reference_json=reference,
        candidate_json=candidate,
        citation_id=edge.id,
    )
    assert row is not None
    return row, edge, stub


def _strong_reference() -> dict[str, Any]:
    """A written GROBID entry that IS a strong title match of the candidate ("The bitter
    lesson" vs "A bitter lesson.")."""
    return {
        "title": "The bitter lesson",
        "authors": ["Richard S Sutton"],
        "year": 2019,
        "url": "http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
        "ids": {},
        "raw": "Richard S Sutton. The bitter lesson. 2019.",
        "source": "grobid",
        "grobid_key": "grobid:b4",
        "strong_written_match": True,
    }


def _unrelated_reference() -> dict[str, Any]:
    """A written GROBID entry that is NOT a strong title match of the candidate (the payload's
    nearest entry is unrelated - the R6c failure mode)."""
    return {
        "title": "Training language models to follow instructions with human feedback",
        "authors": ["Long Ouyang"],
        "year": 2022,
        "ids": {},
        "raw": "Long Ouyang et al. Training language models to follow instructions. 2022.",
        "source": "grobid",
        "grobid_key": "grobid:b24",
        "strong_written_match": False,
    }


_CANDIDATE = {
    "title": "A bitter lesson.",
    "authors": ["N. Whitman"],
    "year": 1999,
    "ids": {"doi": "10.1038/stub"},
    "source": "s2",
}
_LSTM_CANDIDATE = {
    "title": "Long Short-Term Memory",
    "authors": [],
    "year": 1997,
    "ids": {"doi": "10.1162/neco.1997.9.8.1735"},
    "source": "s2",
}


@pytest.mark.db
@pytest.mark.parametrize("basis", [None, "none", "bogus"])
async def test_different_work_without_allowed_basis_keeps_the_link(
    db_session: AsyncSession, basis: str | None
) -> None:
    """R6c: a ``different_work`` with no (allowed) basis is recorded but the S2 link STAYS - the
    verdict and reason are kept for history."""
    citing = await _paper(db_session)
    row, edge, _stub = await _link_check(
        db_session,
        citing,
        reference=_strong_reference(),
        candidate=_CANDIDATE,
        stub_title="A bitter lesson.",
    )
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis=basis,
        work_kind="paper",
        confidence=0.9,
        reason="fake: no positive evidence",
        model="fake",
        prompt_version="simulation",
    )
    assert result.link_kept is True and not result.unlinked
    refreshed = await db_session.get(Citation, edge.id)
    assert refreshed is not None and refreshed.cited_id == _stub.id  # link kept
    assert await db_session.get(Paper, _stub.id) is not None
    assert row.state == ReferenceCheckState.DECIDED.value
    assert row.verdict == ReferenceCheckVerdict.DIFFERENT_WORK.value
    assert row.basis == basis


@pytest.mark.db
async def test_contradicting_basis_without_strong_match_keeps_the_link(
    db_session: AsyncSession,
) -> None:
    """R6c guard: ``contradicting_written_entry`` unlinks only when the payload's best written
    entry is a strong title match of the candidate - an unrelated nearest entry is not evidence
    (the LLaMA/LSTM case)."""
    citing = await _paper(db_session)
    row, edge, _stub = await _link_check(
        db_session,
        citing,
        reference=_unrelated_reference(),
        candidate=_LSTM_CANDIDATE,
        stub_title="Long Short-Term Memory",
    )
    # a raw edge of the unrelated written entry exists - it must NOT be folded or deleted
    raw_edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=_unrelated_reference()["raw"],
        raw_title=_unrelated_reference()["title"],
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(raw_edge)
    await db_session.flush()
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="contradicting_written_entry",
        work_kind="paper",
        confidence=0.9,
        reason="fake: compared two unrelated works",
        model="fake",
        prompt_version="simulation",
    )
    assert result.link_kept is True and not result.unlinked
    refreshed = await db_session.get(Citation, edge.id)
    assert refreshed is not None and refreshed.cited_id == _stub.id
    assert await db_session.get(Citation, raw_edge.id) is not None  # untouched


@pytest.mark.db
async def test_implausible_basis_unlinks_but_never_folds_the_unrelated_entry(
    db_session: AsyncSession,
) -> None:
    """R6c: ``implausible_candidate`` unlinks (positive evidence on the candidate alone), but the
    unrelated nearest written entry is NOT folded into the unlinked edge and its fields are not
    copied onto it - the unlinked edge keeps what the link claimed (the candidate)."""
    citing = await _paper(db_session)
    row, edge, _stub = await _link_check(
        db_session,
        citing,
        reference=_unrelated_reference(),
        candidate=_LSTM_CANDIDATE,
        stub_title="Long Short-Term Memory",
    )
    raw_edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=_unrelated_reference()["raw"],
        raw_title=_unrelated_reference()["title"],
        raw_year=2022,
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(raw_edge)
    await db_session.flush()
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="implausible_candidate",
        work_kind="paper",
        confidence=0.9,
        reason="fake: candidate is a placeholder record",
        model="fake",
        prompt_version="simulation",
    )
    assert result.unlinked is True and not result.link_kept
    assert result.merged_raw_edge is None  # the unrelated entry's raw edge is NOT folded
    refreshed = await db_session.get(Citation, edge.id)
    assert refreshed is not None and refreshed.cited_id is None
    # the unlinked edge keeps the reference as written (the payload's fields)
    assert refreshed.raw_title == _unrelated_reference()["title"]
    assert refreshed.raw_year == 2022
    # the unrelated written entry keeps its own raw edge (never merged away)
    assert await db_session.get(Citation, raw_edge.id) is not None


@pytest.mark.db
async def test_contradicting_basis_with_strong_match_unlinks_and_folds(
    db_session: AsyncSession,
) -> None:
    """R6c: ``contradicting_written_entry`` WITH the strong title match unlinks and folds the
    written entry's raw edge into the unlinked edge (one written reference = one edge)."""
    citing = await _paper(db_session)
    row, edge, _stub = await _link_check(
        db_session,
        citing,
        reference=_strong_reference(),
        candidate=_CANDIDATE,
        stub_title="A bitter lesson.",
    )
    raw_edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference=_strong_reference()["raw"],
        raw_title="The bitter lesson",
        raw_year=2019,
        raw_url="http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(raw_edge)
    await db_session.flush()
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="contradicting_written_entry",
        work_kind="paper",
        confidence=0.9,
        reason="fake: 1999 medical editorial is not the cited 2019 essay",
        model="fake",
        prompt_version="simulation",
    )
    assert result.unlinked is True and result.merged_raw_edge == raw_edge.id
    refreshed = await db_session.get(Citation, edge.id)
    assert refreshed is not None and refreshed.cited_id is None
    assert refreshed.raw_title == "The bitter lesson"
    assert refreshed.raw_year == 2019
    assert await db_session.get(Citation, raw_edge.id) is None  # folded in


@pytest.mark.db
async def test_no_written_evidence_cannot_contradict(db_session: AsyncSession) -> None:
    """A no-written-evidence payload (the reference side is the S2 entry itself, no
    ``grobid_key``) is never a strong match, so ``contradicting_written_entry`` keeps the link
    even though the titles trivially coincide."""
    citing = await _paper(db_session)
    reference = {
        "title": "A multigrid tutorial",
        "authors": ["W. Briggs"],
        "year": 1987,
        "ids": {"s2": "8a2384ff41dc2c337e6aaacbcfd13f74e0e2f1ea"},
        "raw": None,
        "source": "s2",
        "no_written_evidence": True,
    }
    row, edge, _stub = await _link_check(
        db_session,
        citing,
        reference=reference,
        candidate={
            "title": "A multigrid tutorial",
            "authors": ["W. Briggs"],
            "year": 1987,
            "ids": {"s2": "8a2384ff41dc2c337e6aaacbcfd13f74e0e2f1ea"},
            "source": "s2",
        },
        stub_title="A multigrid tutorial",
    )
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="contradicting_written_entry",
        work_kind="book",
        confidence=0.9,
        reason="fake: unrelated field",
        model="fake",
        prompt_version="simulation",
    )
    assert result.link_kept is True and not result.unlinked  # the ResNet case: stays linked
    refreshed = await db_session.get(Citation, edge.id)
    assert refreshed is not None and refreshed.cited_id == _stub.id
    # ... while implausible_candidate would unlink it (model-asserted evidence)
    row2, edge2, _stub2 = await _link_check(
        db_session,
        citing,
        reference=dict(reference),
        candidate={
            "title": "A multigrid tutorial",
            "ids": {"s2": "8a2384ff41dc2c337e6aaacbcfd13f74e0e2f1ea"},
            "source": "s2",
        },
        stub_title="A multigrid tutorial (2nd copy)",
        stub_doi="10.1038/stub2",
    )
    result2 = await apply_verdict(
        db_session,
        row2,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="implausible_candidate",
        work_kind="book",
        confidence=0.9,
        reason="fake",
        model="fake",
        prompt_version="simulation",
    )
    assert result2.unlinked is True
    refreshed2 = await db_session.get(Citation, edge2.id)
    assert refreshed2 is not None and refreshed2.cited_id is None


@pytest.mark.db
async def test_pair_mismatch_split_is_independent_of_basis(db_session: AsyncSession) -> None:
    """A ``pair_mismatch`` ``different_work`` splits regardless of the basis (R6b semantics kept):
    the S2 edge stays linked. (R9: only a junk candidate - implausible basis, generic title, no
    arXiv id - loses its link; see ``test_reference_junk_candidates``. This candidate is
    specific.)"""
    citing = await _paper(db_session)
    stub = Paper(title="Anomaly detection in streams", doi="10.1038/anomaly", status="unprocessed")
    stub.discovered_from = citing.id
    db_session.add(stub)
    await db_session.flush()
    edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    db_session.add(edge)
    await db_session.flush()
    row = await record_check(
        db_session,
        citing_id=citing.id,
        item_key="s2:21",
        kind=ReferenceCheckKind.PAIR_MISMATCH,
        reference_json=_unrelated_reference(),
        candidate_json={
            "title": "Anomaly detection in streams",
            "ids": {"doi": "10.1038/anomaly"},
            "source": "s2",
        },
        citation_id=edge.id,
    )
    assert row is not None
    for basis in (None, "none", "contradicting_written_entry", "implausible_candidate"):
        result = await apply_verdict(
            db_session,
            row,
            verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
            basis=basis,
            work_kind="paper",
            confidence=0.9,
            reason="fake",
            model="fake",
            prompt_version="simulation",
        )
        assert result.split is True and not result.unlinked and not result.link_kept
        refreshed = await db_session.get(Citation, edge.id)
        assert refreshed is not None and refreshed.cited_id == stub.id
        # re-pend the row for the next basis
        row.state = ReferenceCheckState.PENDING.value
        await db_session.flush()
