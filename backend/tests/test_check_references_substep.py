"""tests for the ``check_references`` analysis sub-step
(``paperz.pipeline.steps.analyze.check_references``): batching, verdict application, deferral
on ``LlmUnavailable`` and currency - all with ``FakeLlmClient`` and the rolled-back
``db_session`` fixture."""

import uuid
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext, AnalysisSubstepName
from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.references import (
    CHECKS_PER_CALL,
    ReferenceCheckKind,
    ReferenceCheckState,
    ReferenceCheckVerdict,
)
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.steps.analyze.check_references import CheckReferencesSubstep
from paperz.references.apply import apply_verdict
from paperz.references.checks import pending_checks, record_check
from paperz.schemas.llm_outputs_references import (
    CheckReferencesItemOutput,
    CheckReferencesOutput,
)


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


async def make_paper(session: AsyncSession, title: str = "Paper B", **kwargs: Any) -> Paper:
    paper = Paper(title=title, **kwargs)
    session.add(paper)
    await session.flush()
    return paper


def make_ctx(session: AsyncSession, paper: Paper, llm: FakeLlmClient) -> AnalysisContext:
    return AnalysisContext(
        paper_id=paper.id,
        queue_item_id=uuid.uuid4(),
        session=session,
        llm=llm,
        publish=RecordingPublisher(),
    )


async def make_check(
    session: AsyncSession,
    citing: Paper,
    *,
    item_key: str = "grobid:b1",
    kind: ReferenceCheckKind = ReferenceCheckKind.ARTIFACT_CHECK,
    reference: dict[str, Any] | None = None,
    candidate: dict[str, Any] | None = None,
    citation_id: uuid.UUID | None = None,
) -> ReferenceCheck:
    row = await record_check(
        session,
        citing_id=citing.id,
        item_key=item_key,
        kind=kind,
        reference_json=reference
        or {"title": "Some work", "authors": ["A. Author"], "year": 2020, "source": "grobid"},
        candidate_json=candidate,
        citation_id=citation_id,
    )
    assert row is not None
    return row


def _output(items: list[tuple[str, str] | tuple[str, str, str]]) -> CheckReferencesOutput:
    """A check_references output; a ``different_work`` defaults to the
    ``implausible_candidate`` basis (R6c) unless the item's third element overrides it."""
    out = []
    for item in items:
        item_id, verdict = item[0], item[1]
        basis = (
            item[2]
            if len(item) > 2
            else ("implausible_candidate" if verdict == "different_work" else "none")
        )
        out.append(
            CheckReferencesItemOutput(
                item_id=item_id,
                verdict=cast(Any, verdict),
                basis=cast(Any, basis),
                kind="paper",
                confidence=0.9,
                reason="test",
            )
        )
    return CheckReferencesOutput(items=out)


@pytest.mark.db
async def test_is_current_only_without_pending(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    substep = CheckReferencesSubstep()
    ctx = make_ctx(db_session, paper, FakeLlmClient({}))
    assert await substep.is_current(ctx) is True  # no checks at all
    await make_check(db_session, paper)
    assert await substep.is_current(ctx) is False
    # a decided row does not affect currency
    row = (await pending_checks(db_session, paper.id))[0]
    assert row is not None
    await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.NOT_A_REFERENCE,
        work_kind="other",
        confidence=0.9,
        reason="artifact",
        model="m",
        prompt_version="v1",
    )
    assert await substep.is_current(ctx) is True


@pytest.mark.db
async def test_run_batches_and_applies_same_work(db_session: AsyncSession) -> None:
    """One batched call per chunk; a ``same_work`` verdict links the edge to the candidate's
    stub (created with the candidate's ids) and records the verdict on the row."""
    paper = await make_paper(db_session)
    raw = Citation(
        citing_id=paper.id,
        cited_id=None,
        raw_reference="A. Author. Some work. (2020)",
        sources=["grobid"],
        contexts=[],
        raw_title="Some work",
        raw_year=2020,
        raw_authors="A. Author",
    )
    db_session.add(raw)
    await db_session.flush()
    check = await make_check(
        db_session,
        paper,
        citation_id=raw.id,
        candidate={
            "title": "Some work (published)",
            "authors": ["A. Author"],
            "year": 2021,
            "ids": {"doi": "10.1038/some-work"},
            "source": "s2",
        },
    )
    llm = FakeLlmClient(
        {LlmTask.CHECK_REFERENCES: lambda messages, model: _output([("grobid:b1", "same_work")])}
    )
    substep = CheckReferencesSubstep()
    ctx = make_ctx(db_session, paper, llm)
    await substep.run(ctx)
    assert len(llm.calls) == 1
    assert llm.calls[0].task is LlmTask.CHECK_REFERENCES
    assert llm.calls[0].paper_id == paper.id
    row = await db_session.get(ReferenceCheck, check.id)
    assert row is not None
    assert row.state == ReferenceCheckState.DECIDED.value
    assert row.verdict == ReferenceCheckVerdict.SAME_WORK.value
    assert row.model is not None and row.prompt_version is not None
    edge = await db_session.get(Citation, raw.id)
    assert edge is not None and edge.cited_id is not None
    stub = await db_session.get(Paper, edge.cited_id)
    assert stub is not None and stub.doi == "10.1038/some-work"
    assert "grobid" in (edge.sources or [])


@pytest.mark.db
async def test_run_chunks_large_batches(db_session: AsyncSession) -> None:
    """More pending checks than CHECKS_PER_CALL -> several batched calls, one per chunk."""
    paper = await make_paper(db_session)
    for i in range(CHECKS_PER_CALL + 3):
        await make_check(db_session, paper, item_key=f"grobid:b{i}")

    def responder(messages: Any, model: Any) -> CheckReferencesOutput:
        import json
        import re

        user = next(str(m["content"]) for m in reversed(messages) if m["role"] == "user")
        match = re.search(r"Item ids: (\[.*\])\s*$", user, re.DOTALL)
        assert match is not None
        ids = json.loads(match.group(1))
        return _output([(item_id, "not_a_reference") for item_id in ids])

    llm = FakeLlmClient({LlmTask.CHECK_REFERENCES: responder})
    substep = CheckReferencesSubstep()
    await substep.run(make_ctx(db_session, paper, llm))
    assert len(llm.calls) == 2  # CHECKS_PER_CALL items + 3
    assert not await pending_checks(db_session, paper.id)


@pytest.mark.db
async def test_different_work_unlinks_and_deletes_orphan_stub(db_session: AsyncSession) -> None:
    """``different_work`` removes the link, keeps the reference as written (raw, with its URL),
    and deletes the stub that was created only for that link."""
    paper = await make_paper(db_session)
    stub = await make_paper(
        db_session, title="Wrong work", doi="10.1038/wrong", status="unprocessed"
    )
    stub.discovered_from = paper.id
    edge = Citation(
        citing_id=paper.id,
        cited_id=stub.id,
        raw_reference="Cursor CLI (2025). https://cursor.com/en-US/cli",
        sources=["s2"],
        contexts=[],
        raw_url="https://cursor.com/en-US/cli",
    )
    db_session.add(edge)
    await db_session.flush()
    check = await make_check(
        db_session,
        paper,
        item_key="s2:23",
        kind=ReferenceCheckKind.LINK_CHECK,
        citation_id=edge.id,
        reference={
            "title": None,
            "authors": [],
            "year": 2025,
            "venue": "Cursor. Cursor cli",
            "url": "https://cursor.com/en-US/cli",
            "ids": {},
            "source": "grobid",
        },
        candidate={
            "title": "Cursor",
            "authors": ["K. Ross"],
            "year": 2009,
            "ids": {"doi": "10.1038/wrong"},
            "source": "s2",
        },
    )
    llm = FakeLlmClient(
        {LlmTask.CHECK_REFERENCES: lambda m, o: _output([("s2:23", "different_work")])}
    )
    await CheckReferencesSubstep().run(make_ctx(db_session, paper, llm))
    unlinked_edge = await db_session.get(Citation, edge.id)
    assert unlinked_edge is not None
    assert unlinked_edge.cited_id is None  # unlinked
    assert edge.raw_url == "https://cursor.com/en-US/cli"  # kept as written, with its URL
    assert edge.raw_year == 2025
    assert await db_session.get(Paper, stub.id) is None  # orphan stub deleted
    row = await db_session.get(ReferenceCheck, check.id)
    assert row is not None
    assert row.verdict == ReferenceCheckVerdict.DIFFERENT_WORK.value


@pytest.mark.db
async def test_different_work_keeps_protected_stub(db_session: AsyncSession) -> None:
    """A stub that was added by a user (or processed, a seed, or cited elsewhere) is only
    unlinked, not deleted."""
    from paperz.models.users import User

    paper = await make_paper(db_session)
    user = User(email="u@example.org", password_hash="x", name="U")
    db_session.add(user)
    await db_session.flush()
    stub = await make_paper(
        db_session, title="User-added", doi="10.1038/keep", status="unprocessed"
    )
    stub.added_by = user.id  # added by a user -> protected
    edge = Citation(citing_id=paper.id, cited_id=stub.id, sources=["s2"], contexts=[])
    db_session.add(edge)
    await db_session.flush()
    await make_check(
        db_session,
        paper,
        item_key="s2:1",
        kind=ReferenceCheckKind.LINK_CHECK,
        citation_id=edge.id,
        candidate={"title": "X", "ids": {"doi": "10.1038/keep"}, "source": "s2"},
    )
    llm = FakeLlmClient(
        {LlmTask.CHECK_REFERENCES: lambda m, o: _output([("s2:1", "different_work")])}
    )
    await CheckReferencesSubstep().run(make_ctx(db_session, paper, llm))
    kept_edge = await db_session.get(Citation, edge.id)
    assert kept_edge is not None and kept_edge.cited_id is None
    assert await db_session.get(Paper, stub.id) is not None  # kept


@pytest.mark.db
async def test_not_a_reference_deletes_edge(db_session: AsyncSession) -> None:
    paper = await make_paper(db_session)
    edge = Citation(
        citing_id=paper.id,
        cited_id=None,
        raw_reference="0.82 0.79 91.2",
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(edge)
    await db_session.flush()
    check = await make_check(db_session, paper, citation_id=edge.id)
    llm = FakeLlmClient(
        {LlmTask.CHECK_REFERENCES: lambda m, o: _output([("grobid:b1", "not_a_reference")])}
    )
    await CheckReferencesSubstep().run(make_ctx(db_session, paper, llm))
    assert await db_session.get(Citation, edge.id) is None
    row = await db_session.get(ReferenceCheck, check.id)
    assert row is not None
    assert row.verdict == ReferenceCheckVerdict.NOT_A_REFERENCE.value
    assert row.work_kind == "paper"


@pytest.mark.db
async def test_run_defers_on_llm_unavailable(db_session: AsyncSession) -> None:
    from paperz.contracts.llm import LlmUnavailable

    paper = await make_paper(db_session)
    await make_check(db_session, paper)
    llm = FakeLlmClient({LlmTask.CHECK_REFERENCES: _output([("grobid:b1", "same_work")])})
    llm.unavailable = 1
    substep = CheckReferencesSubstep()
    with pytest.raises(LlmUnavailable):
        await substep.run(make_ctx(db_session, paper, llm))
    # the check stays pending (the item defers, nothing is decided)
    assert len(await pending_checks(db_session, paper.id)) == 1


@pytest.mark.db
async def test_human_citation_types_survive_a_merge(db_session: AsyncSession) -> None:
    """A human citation type on an edge is never lost when a raw edge merges into a linked
    edge on ``same_work``."""
    from paperz.contracts.domain import ClassificationSource
    from paperz.models.analysis import CitationClassification, CitationType

    paper = await make_paper(db_session)
    ct = (
        await db_session.execute(select(CitationType).where(CitationType.key == "uses_method"))
    ).scalar_one()
    stub = await make_paper(db_session, title="Linked", doi="10.1038/linked", status="unprocessed")
    linked = Citation(citing_id=paper.id, cited_id=stub.id, sources=["s2"], contexts=[])
    raw = Citation(
        citing_id=paper.id,
        cited_id=None,
        raw_reference="A. Author. Some work. (2020)",
        sources=["grobid"],
        contexts=[],
    )
    db_session.add(linked)
    db_session.add(raw)
    await db_session.flush()
    db_session.add(
        CitationClassification(
            citation_id=raw.id,
            citation_type_id=ct.id,
            confidence=1.0,
            source=ClassificationSource.HUMAN,
        )
    )
    await db_session.flush()
    check = await make_check(
        db_session,
        paper,
        citation_id=raw.id,
        candidate={"title": "Some work", "ids": {"doi": "10.1038/linked"}, "source": "s2"},
    )
    await apply_verdict(
        db_session,
        check,
        verdict=ReferenceCheckVerdict.SAME_WORK,
        work_kind="paper",
        confidence=0.9,
        reason="same",
        model="m",
        prompt_version="v1",
    )
    # the raw edge merged into the linked edge; the human row moved with it
    assert await db_session.get(Citation, raw.id) is None
    rows = (
        (
            await db_session.execute(
                select(CitationClassification).where(
                    CitationClassification.citation_id == linked.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].source == ClassificationSource.HUMAN


class _StaticReader:
    """A ``SettingsReader`` stand-in with no models (the sub-step list does not depend on them)."""

    async def load(self) -> Any:
        from paperz.llm.settings import LlmRuntimeSettings

        return LlmRuntimeSettings(models={})


def test_substep_registered_in_default_list() -> None:
    from paperz.contracts.analysis import ANALYSIS_ORDER
    from paperz.contracts.fakes import InMemoryPromptRepo
    from paperz.pipeline.steps.analyze import default_substeps

    substeps = default_substeps(
        prompts=InMemoryPromptRepo(),
        settings_reader=_StaticReader(),
    )
    names = [s.name for s in substeps]
    assert names == list(ANALYSIS_ORDER)
    idx = names.index(AnalysisSubstepName.CHECK_REFERENCES)
    assert names[idx + 1] is AnalysisSubstepName.CLASSIFY_CITATIONS


@pytest.mark.db
async def test_link_check_overflow_leaves_the_edge_unlinked(
    db_session: AsyncSession, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R6 review finding 7: beyond MAX_PENDING_CHECKS_PER_PAPER a LINK_CHECK item must not stay
    linked silently - the edge is left unlinked (raw, title shown) and a warning with the
    pending count is logged."""
    import logging

    from paperz.contracts.parsing import ParsedReference
    from paperz.contracts.references import MAX_PENDING_CHECKS_PER_PAPER
    from paperz.contracts.sources import ExternalIds, SourceRef
    from paperz.references import checks as checks_module
    from paperz.references.reconcile import reconcile_s2_edges
    from paperz.references.triage import plan_reconciliation

    paper = await make_paper(db_session)
    stub = await make_paper(
        db_session, title="Wrong work", doi="10.1038/overflow", status="unprocessed"
    )
    stub.discovered_from = paper.id
    edge = Citation(
        citing_id=paper.id, cited_id=stub.id, sources=["s2"], contexts=[], raw_reference=None
    )
    db_session.add(edge)
    await db_session.flush()
    grobid_ref = ParsedReference(
        key="b0", title="Some real reference", authors=["A. Author"], year=2020
    )
    s2_ref = SourceRef(
        ids=ExternalIds(doi="10.1038/overflow"), title="Cursor", year=2009, authors=[]
    )
    plan = plan_reconciliation([grobid_ref], [s2_ref])
    assert plan.s2[0].check is not None  # LINK_CHECK
    doc = ParsedDocument(references=[grobid_ref], mentions=[])
    assert MAX_PENDING_CHECKS_PER_PAPER > 0
    monkeypatch.setattr(checks_module, "MAX_PENDING_CHECKS_PER_PAPER", 0)  # cap reached
    with caplog.at_level(logging.WARNING, logger="paperz.references.reconcile"):
        stats = await reconcile_s2_edges(
            db_session, citing=paper, doc=doc, s2_refs=[s2_ref], plan=plan
        )
    assert stats.checks_recorded == 0
    unlinked = await db_session.get(Citation, edge.id)
    assert unlinked is not None and unlinked.cited_id is None
    assert unlinked.raw_title == "Cursor"
    assert not await pending_checks(db_session, paper.id)
    assert any("pending reference checks" in rec.message for rec in caplog.records)
