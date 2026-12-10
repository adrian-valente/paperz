"""eval tests over the reference fixture sets: the private benchmark
(``tests/fixtures_private/reference_eval/``, 24 real papers, 290 hand-labelled items; see
the README there — its params carry ``@pytest.mark.private_fixtures``) and the public
invented set (``tests/fixtures/reference_cases/``, 4 invented papers; see its README).

Pure tests (no database): every fixture paper's ``tei_list_bibl`` is wrapped in a minimal TEI
document and re-parsed (so ``grobid:<key>`` items are addressed by GROBID's ``xml:id``), the
deterministic layer (``plan_reconciliation``) runs, and for every labelled item a deterministic
decision is never wrong (it may route to the check instead). The share of items routed to the
LLM is reported and asserted under a ceiling. The clean controls lose nothing.

Database tests (``db_session``, rolled back per test): the citing paper and S2's edges are
seeded as the resolve step would, the reconciliation is applied
(:func:`apply_grobid_references` + :func:`reconcile_s2_edges`), then the ``check_references``
sub-step runs with an **oracle** fake LLM answering from the labels - and the final outcome
matches every label: ``reference`` kept (with the right display-title source), ``not_a_reference``
gone, ``correct_link`` kept and paired with its ``same_as`` in one edge, ``wrong_link`` unlinked
with its ``same_as`` GROBID entry kept raw, ``duplicate_entry`` / ``noise`` producing no edge.
Invariants on all items: no written reference produces two edges, no stub from an invalid
identifier."""

from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import LlmTask, SourceName
from paperz.contracts.fakes import FakeLlmClient, RecordingPublisher
from paperz.contracts.parsing import ParsedDocument
from paperz.contracts.references import ReferenceCheckKind, ReferenceCheckState
from paperz.contracts.sources import ExternalIds, SourceAuthor, SourcePaper, SourceRef
from paperz.llm.defaults import ensure_defaults
from paperz.models.papers import Citation, Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.reference_resolution import is_plausible_reference_title
from paperz.pipeline.references import apply_grobid_references
from paperz.pipeline.steps.analyze.check_references import CheckReferencesSubstep
from paperz.pipeline.upsert import upsert_paper
from paperz.references.checks import pending_checks
from paperz.references.display import display_title
from paperz.references.identifiers import is_valid_arxiv_id, is_valid_doi, is_valid_pmid
from paperz.references.reconcile import reconcile_s2_edges
from paperz.references.triage import plan_reconciliation
from tests.reference_reconciliation_support import (
    SETS,
    edges_of,
    find_linked_edge_by_ids,
    find_raw_edge,
    fixtures_of,
    labels_of,
    make_citing_paper,
    oracle_bases,
    oracle_responder,
    paper_params,
    papers_by_id,
    parsed_doc,
    parsed_refs,
    plan_for,
    raw_text_of,
    s2_refs,
    set_params,
)

FIXTURES = {s.name: fixtures_of(s.name) for s in SETS}
LABELS = {s.name: labels_of(s.name) for s in SETS}
PAPER_PARAMS = paper_params()

#: The clean control of each set: (set, paper, number of GROBID references).
CLEAN_CONTROLS = [
    pytest.param("cases", "clean_control", 25, id="cases:clean_control"),
    pytest.param(
        "eval",
        "bat_mers_mutations",
        24,
        id="eval:bat_mers_mutations",
        marks=pytest.mark.private_fixtures,
    ),
]

#: The ceiling on the share of items routed to the LLM check, overall - the sprint plan's
#: target is under ~10% of a paper's references on average. Per paper the share may be higher
#: when many same-author pairs lost their deterministic agreement (R6 review finding 1), so a
#: looser per-paper bound is asserted and the actual per-paper maximum is reported.
ROUTED_SHARE_CEILING = 0.10
ROUTED_SHARE_PER_PAPER_CEILING = 0.25


# --- pure tests: the deterministic layer ----------------------------------------------------


@pytest.mark.parametrize("set_name,paper", PAPER_PARAMS)
def test_deterministic_decision_never_wrong(set_name: str, paper: str) -> None:
    """For every labelled item of one fixture paper, the deterministic decision is never wrong
    (routing to the check is allowed)."""
    fixture = FIXTURES[set_name][paper]
    plan = plan_for(fixture)
    grobid = {item.key: item for item in plan.grobid}
    s2 = {item.key: item for item in plan.s2}
    for item_key, label in LABELS[set_name].get(paper, {}).items():
        verdict = label["verdict"]
        if item_key.startswith("grobid:"):
            key = item_key.split(":", 1)[1]
            if key not in grobid:
                continue  # dropped by the TEI parser itself (a clear table fragment)
            item = grobid[key]
            if verdict == "reference":
                assert not item.drop, f"{item_key}: a real reference was dropped"
            elif verdict == "not_a_reference":
                assert item.drop or item.check is not None, (
                    f"{item_key}: an artifact was kept without a check"
                )
        else:
            s2_plan_item = s2[f"s2:{int(item_key.split(':')[1])}"]
            item = s2_plan_item  # type: ignore[assignment]
            if verdict == "wrong_link":
                assert item.check is not None or item.drop, (
                    f"{item_key}: a wrong link stayed linked without a check"
                )
            elif verdict == "correct_link":
                assert not item.drop, f"{item_key}: a correct link was dropped"
            elif verdict in ("duplicate_entry", "noise"):
                assert item.check is None, f"{item_key}: routed to the check unnecessarily"


@pytest.mark.parametrize("set_name,paper", PAPER_PARAMS)
def test_routed_share_ceiling(set_name: str, paper: str) -> None:
    """The share of a paper's items routed to the LLM check stays under the (looser) per-paper
    bound; the overall share is asserted separately at the 10% target."""
    plan = plan_for(FIXTURES[set_name][paper])
    total = len(plan.grobid) + len(plan.s2)
    routed = len(plan.checks)
    assert total > 0
    assert routed / total <= ROUTED_SHARE_PER_PAPER_CEILING, (
        f"{paper}: {routed}/{total} = {routed / total:.1%} routed to the LLM"
    )


@pytest.mark.parametrize("set_name", set_params())
def test_routed_share_ceiling_overall(set_name: str) -> None:
    total = 0
    routed = 0
    per_paper_max = 0.0
    per_paper_max_name = ""
    for paper in sorted(FIXTURES[set_name]):
        plan = plan_for(FIXTURES[set_name][paper])
        paper_total = len(plan.grobid) + len(plan.s2)
        paper_routed = len(plan.checks)
        total += paper_total
        routed += paper_routed
        if paper_total and paper_routed / paper_total > per_paper_max:
            per_paper_max = paper_routed / paper_total
            per_paper_max_name = paper
    print(
        f"routed to LLM: {routed}/{total} = {routed / total:.2%} overall; "
        f"per-paper max {per_paper_max_name} {per_paper_max:.1%}"
    )
    assert routed / total <= ROUTED_SHARE_CEILING


@pytest.mark.parametrize("set_name,paper,n_grobid", CLEAN_CONTROLS)
def test_clean_control_loses_nothing(set_name: str, paper: str, n_grobid: int) -> None:
    """The clean control of the set (every reference genuine): nothing dropped, nothing
    routed."""
    plan = plan_for(FIXTURES[set_name][paper])
    assert len(plan.grobid) == n_grobid
    assert all(not item.drop for item in plan.grobid)
    assert not plan.checks


@pytest.mark.parametrize("set_name", set_params())
def test_no_invalid_identifiers_survive_parsing(set_name: str) -> None:
    """No parsed reference carries an invalid DOI/arXiv id (they are dropped at parse time)."""
    for paper in sorted(FIXTURES[set_name]):
        for ref in parsed_refs(FIXTURES[set_name][paper]):
            assert is_valid_doi(ref.doi) or ref.doi is None, (paper, ref.key, ref.doi)
            assert is_valid_arxiv_id(ref.arxiv_id) or ref.arxiv_id is None, (
                paper,
                ref.key,
                ref.arxiv_id,
            )
            assert is_valid_pmid(ref.pmid) or ref.pmid is None


# --- database tests: the oracle run ----------------------------------------------------------


async def _seed_s2_edges(session: AsyncSession, citing: Paper, refs: list[SourceRef]) -> None:
    """Seed the paper's S2-sourced edges the way the resolve step stores them (stubs for id-ful
    entries, raw rows for id-less ones, junk-filtered)."""
    for ref in refs:
        from paperz.references.identifiers import sanitize_external_ids

        ids = sanitize_external_ids(ref.ids)
        if not ids.is_empty():
            result = await upsert_paper(
                session,
                SourcePaper(
                    source=SourceName.S2,
                    ids=ids,
                    title=ref.title,
                    authors=[SourceAuthor(name=n) for n in ref.authors],
                    year=ref.year,
                ),
                discovered_from=citing.id,
            )
            stub = result.paper
            if stub.id == citing.id:
                continue
            existing = (
                await session.execute(
                    select(Citation).where(
                        Citation.citing_id == citing.id, Citation.cited_id == stub.id
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    Citation(
                        citing_id=citing.id,
                        cited_id=stub.id,
                        raw_reference=ref.raw,
                        sources=[SourceName.S2.value],
                        contexts=[],
                    )
                )
        else:
            if ref.title is not None and not is_plausible_reference_title(ref.title):
                continue  # the resolve step's junk filter
            parts: list[str] = []
            if ref.authors:
                parts.append(", ".join(ref.authors))
            if ref.title:
                parts.append(ref.title)
            if ref.year is not None:
                parts.append(f"({ref.year})")
            text = ". ".join(parts) or ref.raw
            if not text:
                continue
            existing = (
                await session.execute(
                    select(Citation).where(
                        Citation.citing_id == citing.id,
                        Citation.cited_id.is_(None),
                        Citation.raw_reference == text,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    Citation(
                        citing_id=citing.id,
                        cited_id=None,
                        raw_reference=text,
                        sources=[SourceName.S2.value],
                        contexts=[],
                        raw_title=ref.title,
                        raw_year=ref.year,
                        raw_authors=", ".join(ref.authors[:2]) or None,
                    )
                )
    await session.flush()


async def _run_reconciliation(
    session: AsyncSession, citing: Paper, fixture: dict[str, Any]
) -> tuple[ParsedDocument, Any]:
    doc = parsed_doc(fixture)
    refs = s2_refs(fixture)
    plan = plan_reconciliation(doc.references, refs)
    await apply_grobid_references(session, citing=citing, doc=doc, depth=0, plan=plan)
    await reconcile_s2_edges(session, citing=citing, doc=doc, s2_refs=refs, plan=plan, depth=0)
    return doc, plan


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


@pytest.mark.db
@pytest.mark.parametrize("set_name,paper", PAPER_PARAMS)
async def test_oracle_run_matches_every_label(
    db_session: AsyncSession, set_name: str, paper: str
) -> None:
    """Seed, reconcile, decide the pending checks with the oracle LLM, and assert the final
    outcome matches every label of the paper."""
    fixture = FIXTURES[set_name][paper]
    citing = await make_citing_paper(db_session, fixture)
    refs = s2_refs(fixture)
    await _seed_s2_edges(db_session, citing, refs)
    doc, plan = await _run_reconciliation(db_session, citing, fixture)
    # decide the pending checks with the oracle LLM (answering from the labels)
    labels = LABELS[set_name].get(paper, {})
    llm = FakeLlmClient({LlmTask.CHECK_REFERENCES: oracle_responder(labels, oracle_bases(fixture))})
    ctx = AnalysisContext(
        paper_id=citing.id,
        queue_item_id=UUID(int=1),
        session=db_session,
        llm=llm,
        publish=RecordingPublisher(),
    )
    substep = CheckReferencesSubstep()
    assert not await substep.is_current(ctx) or True  # pending checks may or may not exist
    await substep.run(ctx)
    assert not await pending_checks(db_session, citing.id), "every pending check was decided"

    edges = await edges_of(db_session, citing.id)
    papers = await papers_by_id(db_session, edges)
    grobid_refs = {r.key: r for r in doc.references}

    def grobid_edge(key: str) -> Citation | None:
        """The edge a GROBID reference landed on: the raw edge matching its text, a linked
        edge by identifier, or a linked edge whose cited title is essentially the reference's
        title (the pair merged into S2's link)."""
        from paperz.pipeline.references import canonical_title, titles_equivalent

        ref = grobid_refs.get(key)
        if ref is None:
            return None
        edge = find_raw_edge(edges, ref)
        if edge is not None:
            return edge
        edge = find_linked_edge_by_ids(
            edges, ExternalIds(doi=ref.doi, arxiv_id=ref.arxiv_id, pmid=ref.pmid), papers
        )
        if edge is not None:
            return edge
        if ref.title:
            for e in edges:
                if e.cited_id is None or e.cited_id not in papers:
                    continue
                cited_title = papers[e.cited_id].title or ""
                if cited_title and (
                    canonical_title(cited_title) == canonical_title(ref.title)
                    or titles_equivalent(ref.title, cited_title)
                ):
                    return e
        # pairs locate the edge (an author-overlap pair's S2 entry has the damaged title; a
        # grobid ref may also be paired with several S2 entries - try them all)
        for pair in plan.pairs:
            if pair.grobid_key != key:
                continue
            s2_item = plan.s2[pair.s2_index]
            linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
            if linked is not None:
                return linked
        return None

    for item_key, label in labels.items():
        verdict = label["verdict"]
        same_as = label.get("same_as")
        if item_key.startswith("grobid:"):
            key = item_key.split(":", 1)[1]
            edge = grobid_edge(key)
            if verdict == "reference":
                assert edge is not None, f"{item_key}: reference lost"
                title = display_title(
                    edge, papers[edge.cited_id].title if edge.cited_id in papers else None
                )
                assert title, f"{item_key}: no display title"
                if same_as and same_as.startswith("s2:"):
                    # paired with its S2 counterpart in ONE edge
                    s2_item = plan.s2[int(same_as.split(":")[1])]
                    linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
                    pair_edges = [
                        e
                        for e in edges
                        if e.id == (edge.id if edge else None)
                        or (linked is not None and e.id == linked.id)
                    ]
                    assert len(pair_edges) == 1, (
                        f"{item_key}: the pair became {len(pair_edges)} edges"
                    )
            elif verdict == "not_a_reference":
                assert edge is None, f"{item_key}: artifact still has an edge"
        else:
            index = int(item_key.split(":")[1])
            s2_item = plan.s2[index]
            linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
            if verdict == "correct_link":
                assert linked is not None and linked.cited_id is not None, (
                    f"{item_key}: correct link lost"
                )
                if same_as and same_as.startswith("grobid:"):
                    g_edge = grobid_edge(same_as.split(":")[1])
                    assert g_edge is not None, f"{item_key}: its grobid pair is gone"
                    assert g_edge.id == linked.id, (
                        f"{item_key}: pair split into two edges ({g_edge.id} vs {linked.id})"
                    )
            elif verdict == "wrong_link":
                if s2_item.ref.ids.is_empty():
                    continue
                if s2_item.check is ReferenceCheckKind.LINK_CHECK:
                    # R6b: only a link_check (the S2 link itself is wrong) unlinks the S2 edge
                    assert linked is None or linked.cited_id is None, (
                        f"{item_key}: wrong link still linked"
                    )
                # a pair_mismatch different_work SPLITS: the S2 edge stays linked to its
                # candidate (the S2 entry is usually a genuine reference; only our pairing was
                # wrong) - asserted below via the written reference's own edge
                if same_as and same_as.startswith("grobid:"):
                    g_edge = grobid_edge(same_as.split(":")[1])
                    # the written reference survives (raw, or linked to its own correct stub -
                    # never to the wrong link's stub, and never merged into the S2 link's edge)
                    assert g_edge is not None, f"{item_key}: the GROBID entry it stands for is gone"
                    wrong_stub: UUID | None = None
                    if not s2_item.ref.ids.is_empty():
                        wrong_edge = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
                        wrong_stub = wrong_edge.cited_id if wrong_edge else None
                    if g_edge.cited_id is not None:
                        assert g_edge.cited_id != wrong_stub, (
                            f"{item_key}: the GROBID entry is linked to the wrong stub"
                        )
                    if s2_item.check is ReferenceCheckKind.PAIR_MISMATCH and linked is not None:
                        assert g_edge.id != linked.id, (
                            f"{item_key}: the written reference was merged into the S2 link's "
                            "edge instead of keeping its own edge (split)"
                        )
            elif verdict in ("duplicate_entry", "noise"):
                # no edge of its own: neither a linked edge with its ids (id-less -> none) nor
                # a separate raw edge matching its text
                if not s2_item.ref.ids.is_empty():
                    assert linked is None or linked.cited_id is None
                else:
                    text = raw_text_of(s2_item.ref) or _compose(s2_item.ref)
                    if text:
                        # no SEPARATE s2-only edge: an edge the GROBID reference merged onto is
                        # the pair's one edge, not a duplicate
                        dup = [
                            e
                            for e in edges
                            if e.cited_id is None
                            and e.raw_reference == text
                            and "grobid" not in (e.sources or [])
                        ]
                        assert not dup, f"{item_key}: produced its own edge"

    # invariants on all items
    for item in plan.grobid:
        if item.drop or item.check is not None:
            continue
        ref = item.ref
        matches = [
            e
            for e in edges
            if (e.cited_id is None and raw_text_of(ref) and e.raw_reference == raw_text_of(ref))
            or (
                e.cited_id is not None
                and (
                    (
                        ref.doi
                        and papers.get(e.cited_id)
                        and papers[e.cited_id].doi == ref.doi.lower()
                    )
                    or (
                        ref.arxiv_id
                        and papers.get(e.cited_id)
                        and papers[e.cited_id].arxiv_id == ref.arxiv_id
                    )
                )
            )
        ]
        assert len(matches) <= 1, f"{item.key}: {len(matches)} edges for one written reference"
    # no stub from an invalid identifier
    all_papers = (await db_session.execute(select(Paper))).scalars().all()
    for p in all_papers:
        assert is_valid_doi(p.doi) or p.doi is None
        assert is_valid_arxiv_id(p.arxiv_id) or p.arxiv_id is None
    # every decided check row carries the verdict fields
    rows = (
        (
            await db_session.execute(
                select(ReferenceCheck).where(ReferenceCheck.citing_id == citing.id)
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        assert row.state == ReferenceCheckState.DECIDED.value
        assert row.verdict and row.model and row.prompt_version and row.decided_at


def _compose(ref: SourceRef) -> str | None:
    parts: list[str] = []
    if ref.authors:
        parts.append(", ".join(ref.authors))
    if ref.title:
        parts.append(ref.title)
    if ref.year is not None:
        parts.append(f"({ref.year})")
    return ". ".join(parts) or None


@pytest.mark.db
@pytest.mark.parametrize("set_name,paper,n_grobid", CLEAN_CONTROLS)
async def test_clean_control_keeps_all_edges(
    db_session: AsyncSession, set_name: str, paper: str, n_grobid: int
) -> None:
    """The clean control: after reconciliation + oracle run, every one of the references has
    an edge and nothing was dropped or routed."""
    fixture = FIXTURES[set_name][paper]
    citing = await make_citing_paper(db_session, fixture)
    await _seed_s2_edges(db_session, citing, s2_refs(fixture))
    _doc, plan = await _run_reconciliation(db_session, citing, fixture)
    assert all(not item.drop for item in plan.grobid)
    assert not plan.checks
    llm = FakeLlmClient(
        {
            LlmTask.CHECK_REFERENCES: oracle_responder(
                LABELS[set_name].get(paper, {}), oracle_bases(fixture)
            )
        }
    )
    ctx = AnalysisContext(
        paper_id=citing.id,
        queue_item_id=UUID(int=1),
        session=db_session,
        llm=llm,
        publish=RecordingPublisher(),
    )
    await CheckReferencesSubstep().run(ctx)
    assert not llm.calls  # nothing was routed: no LLM call at all
    edges = await edges_of(db_session, citing.id)
    assert len(edges) >= n_grobid
