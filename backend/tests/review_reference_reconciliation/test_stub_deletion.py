"""Review tests: the stub-deletion rule's data safety, and whether it actually fires on
the production code path.

The rule: a stub created only for one link is deleted when it was never processed, is not a
seed, has no other citing edge and was not added by a user. The analyze step runs its
sub-steps inside ``session.no_autoflush`` (pipeline/steps/analyze/__init__.py), so these
tests also exercise that path.
"""

import uuid
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.references import ReferenceCheckKind, ReferenceCheckVerdict
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Citation, Paper
from paperz.models.users import User, UserPaperState
from paperz.references.apply import apply_verdict, maybe_delete_stub
from paperz.references.checks import record_check


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def _citing(db_session: AsyncSession) -> Paper:
    paper = Paper(title="Citing", status="ready")
    db_session.add(paper)
    await db_session.flush()
    return paper


async def _stub(db_session: AsyncSession, citing: Paper, **kwargs: Any) -> Paper:
    kwargs.setdefault("status", "unprocessed")
    stub = Paper(
        title="Stub",
        doi=f"10.1038/{uuid.uuid4().hex[:8]}",
        discovered_from=citing.id,
        **kwargs,
    )
    db_session.add(stub)
    await db_session.flush()
    return stub


async def _check(session: AsyncSession, citing: Paper, edge: Citation) -> Any:
    return await record_check(
        session,
        citing_id=citing.id,
        item_key="s2:0",
        kind=ReferenceCheckKind.LINK_CHECK,
        reference_json={"title": "Some reference", "source": "grobid"},
        candidate_json={"title": "Stub", "ids": {"doi": "10.1038/x"}, "source": "s2"},
        citation_id=edge.id,
    )


async def _different_work(session: AsyncSession, check: Any) -> Any:
    return await apply_verdict(
        session,
        check,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="implausible_candidate",  # R6c: an allowed unlink basis
        work_kind="paper",
        confidence=0.9,
        reason="different",
        model="m",
        prompt_version="v1",
    )


# --- the rule's protections (must all hold) --------------------------------------------------


@pytest.mark.db
async def test_seed_stub_is_never_deleted(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    stub = await _stub(db_session, citing, in_library=True)
    assert await maybe_delete_stub(db_session, stub.id, citing_id=citing.id) is False
    assert await db_session.get(Paper, stub.id) is not None


@pytest.mark.db
async def test_user_added_stub_is_never_deleted(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    user = User(email="u@example.org", password_hash="x", name="U")
    db_session.add(user)
    await db_session.flush()
    stub = await _stub(db_session, citing, added_by=user.id)
    assert await maybe_delete_stub(db_session, stub.id, citing_id=citing.id) is False


@pytest.mark.db
async def test_processed_stub_is_never_deleted(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    stub = await _stub(db_session, citing, status="ready")
    assert await maybe_delete_stub(db_session, stub.id, citing_id=citing.id) is False
    stub2 = await _stub(db_session, citing)
    from paperz.contracts.pipeline import StepName

    stub2.last_completed_step = StepName.RESOLVE
    assert await maybe_delete_stub(db_session, stub2.id, citing_id=citing.id) is False


@pytest.mark.db
async def test_stub_cited_by_another_paper_is_never_deleted(db_session: AsyncSession) -> None:
    citing = await _citing(db_session)
    other = await _citing(db_session)
    stub = await _stub(db_session, citing)
    db_session.add(Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[]))
    db_session.add(Citation(citing_id=other.id, cited_id=stub.id, sources=["s2"], contexts=[]))
    await db_session.flush()
    assert await maybe_delete_stub(db_session, stub.id, citing_id=citing.id) is False


# --- the rule must actually fire on the different_work path ----------------------------------


@pytest.mark.db
async def test_different_work_deletes_orphan_stub(db_session: AsyncSession) -> None:
    """Control: with autoflush on (a direct call), different_work unlinks and deletes the
    orphan stub."""
    citing = await _citing(db_session)
    stub = await _stub(db_session, citing)
    edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    db_session.add(edge)
    await db_session.flush()
    check = await _check(db_session, citing, edge)
    result = await _different_work(db_session, check)
    await db_session.flush()
    assert result.unlinked and result.stub_deleted == stub.id
    kept_edge = await db_session.get(Citation, edge.id)
    assert kept_edge is not None and kept_edge.cited_id is None
    assert await db_session.get(Paper, stub.id) is None


@pytest.mark.db
async def test_different_work_deletes_orphan_stub_under_no_autoflush(
    db_session: AsyncSession,
) -> None:
    """The production path: the analyze step runs sub-steps inside ``session.no_autoflush``.
    ``apply_verdict`` clears ``edge.cited_id`` and then asks ``maybe_delete_stub`` — under
    no_autoflush the pending UPDATE is not flushed, so the "no other citing edge" count still
    sees the edge itself and the orphan stub is never deleted."""
    citing = await _citing(db_session)
    stub = await _stub(db_session, citing)
    edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    db_session.add(edge)
    await db_session.flush()
    check = await _check(db_session, citing, edge)
    with db_session.no_autoflush:
        result = await _different_work(db_session, check)
    await db_session.flush()
    assert result.unlinked
    assert await db_session.get(Paper, stub.id) is None, (
        "orphan stub survived the different_work verdict under no_autoflush "
        f"(stub_kept={result.stub_kept}, notes={result.notes})"
    )


@pytest.mark.db
async def test_not_a_reference_deletes_a_raw_artifact_edge_under_no_autoflush(
    db_session: AsyncSession,
) -> None:
    """not_a_reference deletes the artifact's own RAW edge (explicit flush inside apply_verdict,
    so it works under no_autoflush too)."""
    citing = await _citing(db_session)
    edge = Citation(
        citing_id=citing.id,
        cited_id=None,
        raw_reference="0.82 0.79 91.2",
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(edge)
    await db_session.flush()
    check = await _check(db_session, citing, edge)
    with db_session.no_autoflush:
        result = await apply_verdict(
            db_session,
            check,
            verdict=ReferenceCheckVerdict.NOT_A_REFERENCE,
            work_kind="other",
            confidence=0.9,
            reason="artifact",
            model="m",
            prompt_version="v1",
        )
    await db_session.flush()
    assert result.edge_deleted is True
    assert await db_session.get(Citation, edge.id) is None


@pytest.mark.db
async def test_not_a_reference_never_removes_a_linked_s2_citation(
    db_session: AsyncSession,
) -> None:
    """R6b: not_a_reference only removes the artifact side - a LINKED S2 edge (a genuine
    citation of another work) and its stub are never removed by it."""
    citing = await _citing(db_session)
    stub = await _stub(db_session, citing)
    edge = Citation(citing_id=citing.id, cited_id=stub.id, sources=["s2"], contexts=[])
    db_session.add(edge)
    await db_session.flush()
    check = await _check(db_session, citing, edge)
    with db_session.no_autoflush:
        result = await apply_verdict(
            db_session,
            check,
            verdict=ReferenceCheckVerdict.NOT_A_REFERENCE,
            work_kind="other",
            confidence=0.9,
            reason="artifact",
            model="m",
            prompt_version="v1",
        )
    await db_session.flush()
    assert result.edge_deleted is False
    kept = await db_session.get(Citation, edge.id)
    assert kept is not None and kept.cited_id == stub.id  # the link stays
    assert await db_session.get(Paper, stub.id) is not None  # the stub stays


# --- the merge path in reconcile --------------------------------------------------------------


@pytest.mark.db
async def test_merge_of_duplicate_linked_edges_deletes_the_lost_stub(
    db_session: AsyncSession,
) -> None:
    """When two linked edges of one written reference merge, the stub of the absorbed edge
    goes through the deletion rule (it is orphaned by the merge)."""
    from paperz.references.reconcile import _merge_edge_rows

    citing = await _citing(db_session)
    stub_kept = await _stub(db_session, citing)
    stub_lost = await _stub(db_session, citing)
    target = Citation(citing_id=citing.id, cited_id=stub_kept.id, sources=["s2"], contexts=[])
    source = Citation(citing_id=citing.id, cited_id=stub_lost.id, sources=["s2"], contexts=[])
    db_session.add(target)
    db_session.add(source)
    await db_session.flush()
    await _merge_edge_rows(db_session, source, target, citing_id=citing.id)
    await db_session.delete(source)
    await db_session.flush()
    assert await db_session.get(Paper, stub_kept.id) is not None
    assert await db_session.get(Paper, stub_lost.id) is None, (
        "the absorbed edge's orphan stub was not deleted by the merge"
    )


# --- user data on a stub ---------------------------------------------------------------------


@pytest.mark.db
async def test_stub_with_a_user_note_is_never_deleted(db_session: AsyncSession) -> None:
    """R6 review decision: a stub carrying human data (here a note, R5's
    ``user_paper_state.note_md``) is never deleted by the stub-deletion rule."""
    citing = await _citing(db_session)
    user = User(email="n@example.org", password_hash="x", name="N")
    db_session.add(user)
    await db_session.flush()
    stub = await _stub(db_session, citing)
    db_session.add(UserPaperState(user_id=user.id, paper_id=stub.id, note_md="remember this"))
    await db_session.flush()
    deleted = await maybe_delete_stub(db_session, stub.id, citing_id=citing.id)
    await db_session.flush()
    assert deleted is False
    assert await db_session.get(Paper, stub.id) is not None
    assert (
        await db_session.execute(select(UserPaperState).where(UserPaperState.paper_id == stub.id))
    ).scalar_one_or_none() is not None
