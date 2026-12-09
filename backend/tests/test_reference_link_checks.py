"""Tests for the written reference behind an S2 link check (``paperz.references.written``), the
``check_references`` prompt (v3, folded into migration 0018), the split semantics of
``different_work`` / ``not_a_reference`` in ``apply_verdict``, the ``--simulate-verdicts``
rehearsal flag, and the eval's wrong_link payload assertion.

Pure tests run the production payload builders over the eval fixtures; database tests seed the
``freehand`` fixture (the live "bitter lesson" case) end to end: the link_check row carries the
written GROBID entry as its reference side, a pair_mismatch ``different_work`` splits the pair
(the S2 link stays), a link_check ``different_work`` unlinks the wrong S2 link and keeps one
edge for the written reference, and fake verdicts on every pending check lose no S2-linked
citation except the link_check edges.
"""

import json
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.analysis import AnalysisContext
from paperz.contracts.domain import LlmTask
from paperz.contracts.fakes import (
    FakeLlmClient,
    InMemoryBlobStore,
    InMemoryCacheRepo,
    RecordingPublisher,
)
from paperz.contracts.references import (
    ReferenceCheckKind,
    ReferenceCheckState,
    ReferenceCheckVerdict,
)
from paperz.contracts.repos import CachedResponse
from paperz.core.http import utcnow
from paperz.devtools.reconcile_refs import reconcile_paper, run
from paperz.devtools.reference_eval import main as eval_main
from paperz.devtools.reference_eval import wrong_link_payload_report
from paperz.llm.defaults import ensure_defaults
from paperz.llm.defaults.references import (
    CHECK_REFERENCES_TEMPLATE,
    CheckReferencesInput,
    CheckReferencesItem,
    ReferenceView,
    render_check_references,
)
from paperz.models.analysis import PaperText
from paperz.models.papers import Paper
from paperz.models.references import ReferenceCheck
from paperz.pipeline.steps.analyze.check_references import CheckReferencesSubstep
from paperz.references.apply import apply_verdict, is_junk_candidate
from paperz.references.checks import check_input_items, pending_checks
from paperz.references.written import (
    contexts_for_keys,
    grobid_check_payloads,
    s2_check_payloads,
    score_written_candidate,
    strip_leading_article,
    written_candidates_for,
)
from tests.reference_reconciliation_support import (
    TEI_WRAPPER,
    edges_of,
    labels_by_paper,
    load_eval_fixtures,
    make_citing_paper,
    oracle_bases,
    oracle_responder,
    parsed_doc,
    plan_for,
    raw_text_of,
    s2_refs,
)
from tests.test_reference_eval import _run_reconciliation, _seed_s2_edges

FIXTURES = load_eval_fixtures()
LABELS = labels_by_paper()


@pytest.fixture(autouse=True)
async def _defaults(db_session: AsyncSession) -> None:
    await ensure_defaults(db_session)


# --- pure: the scorer and the candidate selection --------------------------------------------


def test_strip_leading_article() -> None:
    assert strip_leading_article("the bitter lesson") == "bitter lesson"
    assert strip_leading_article("a bitter lesson") == "bitter lesson"
    assert strip_leading_article("an anomaly") == "anomaly"
    assert strip_leading_article("bitter lesson") == "bitter lesson"


def _g(
    key: str,
    title: str | None,
    authors: list[str] | None = None,
    year: int | None = None,
    venue: str | None = None,
    url: str | None = None,
) -> Any:
    from paperz.contracts.parsing import ParsedReference

    return ParsedReference(
        key=key, title=title, authors=authors or [], year=year, venue=venue, url=url
    )


def _s2(
    title: str | None,
    authors: list[str] | None = None,
    year: int | None = None,
    contexts: list[str] | None = None,
) -> Any:
    from paperz.contracts.sources import SourceRef

    return SourceRef(title=title, authors=authors or [], year=year, contexts=contexts or [])


def test_score_article_variant_title_equality() -> None:
    """\"A bitter lesson.\" vs \"The bitter lesson\" is a top title match (article stripped)."""
    g = _g("b4", "The bitter lesson", ["Richard S Sutton"], 2019)
    s2 = _s2("A bitter lesson.", ["N. Whitman"], 1999)
    score = score_written_candidate(g, s2)
    assert score >= 3.0  # the exact-after-article-strip bonus dominates; years never penalize


def test_score_phrase_and_word_hits() -> None:
    """A multi-word S2 title occurring inside the written title scores as a phrase; a single
    distinctive word occurring in the written entry's authors/URL scores as a word hit."""
    g = _g(
        "b7",
        "Unified rational protein engineering with sequence-based deep representation learning",
    )
    assert score_written_candidate(g, _s2("Representation Learning")) >= 2.5
    g = _g("b14", None, ["Google Gemini"], 2025, url="https://google-gemini.github.io/gemini-cli/")
    assert score_written_candidate(g, _s2("Google")) >= 0.7


def test_score_venue_is_not_searched() -> None:
    """A proceedings-volume S2 entry must not match every paper published in that venue."""
    g = _g(
        "b20",
        "Swe-bench: Can language models resolve real-world github issues?",
        ["Carlos E Jimenez"],
        2024,
        venue="The Twelfth International Conference on Learning Representations, ICLR 2024",
    )
    s2 = _s2(
        "The Twelfth International Conference on Learning Representations, ICLR 2024, "
        "Vienna, Austria, May 7-11, 2024",
        [],
        2024,
    )
    assert score_written_candidate(g, s2) < 0.7


def test_score_surnames_and_year_bonus() -> None:
    g = _g("b1", "Quantum gravity in a nutshell", ["Ada Lovelace", "Bob Doe"], 2020)
    s2 = _s2("Medieval poetry anthology", ["Ada Lovelace", "Carl Ex"], 2021)
    assert score_written_candidate(g, s2) == pytest.approx(1.0)  # one surname + year bonus
    far = score_written_candidate(g, _s2("Medieval poetry anthology", ["Ada Lovelace"], 1990))
    assert far == pytest.approx(0.5)  # the year gap is no penalty, just no bonus


def test_written_candidates_top3_floor_and_exclusions() -> None:
    plan = plan_for(FIXTURES["freehand"])
    s2_item = plan.s2[22]  # "A bitter lesson." 1999 -> link_check, same_as grobid:b4
    assert s2_item.check is ReferenceCheckKind.LINK_CHECK
    candidates = written_candidates_for(plan, s2_item)
    assert next(c.key for c in candidates) == "b4"
    assert len(candidates) <= 3
    # the pair's own entry is excluded when given
    paired = plan.s2[21]
    assert paired.pair is not None
    alts = written_candidates_for(plan, paired, exclude_key=paired.pair.grobid_key)
    assert paired.pair.grobid_key not in {c.key for c in alts}


def test_contexts_for_keys() -> None:
    doc = parsed_doc(FIXTURES["freehand"])
    # the fixture wrapper has no body mentions: no contexts, but the call is safe
    assert contexts_for_keys(doc, ["b4"]) == []


# --- pure: the production payload builders ----------------------------------------------------


def test_s2_check_payloads_link_check_with_written_evidence() -> None:
    """The Freehand \"bitter lesson\" link_check: the reference side is the written GROBID entry
    (with alternatives), the candidate the S2 entry - not the S2 entry compared with itself."""
    fixture = FIXTURES["freehand"]
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    payloads = s2_check_payloads(plan, doc, plan.s2[22], stub_view=None)
    assert payloads.written_keys[0] == "grobid:b4"
    assert payloads.reference_json["title"] == "The bitter lesson"
    assert payloads.reference_json["grobid_key"] == "grobid:b4"
    assert payloads.reference_json["authors"] == ["Richard S Sutton"]
    assert payloads.reference_json["year"] == 2019
    assert "written_candidates" in payloads.reference_json
    assert "no_written_evidence" not in payloads.reference_json
    # no stub in the eval: the candidate is the S2 entry's own view
    assert payloads.candidate_json is not None
    assert payloads.candidate_json["title"] == "A bitter lesson."
    assert payloads.candidate_json["year"] == 1999


def test_s2_check_payloads_no_written_evidence_marker() -> None:
    """A link_check with no plausible written entry says so explicitly (and keeps the S2 entry's
    own contexts when it has any)."""
    fixture = FIXTURES["agents_last_exam"]
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    item = plan.s2[19]  # the ICLR 2024 proceedings volume
    assert item.check is ReferenceCheckKind.LINK_CHECK
    payloads = s2_check_payloads(plan, doc, item, stub_view={"title": "stub", "source": "s2"})
    assert payloads.written_keys == []
    assert payloads.reference_json["no_written_evidence"] is True
    assert "written_candidates" not in payloads.reference_json
    assert payloads.candidate_json == {"title": "stub", "source": "s2"}  # the stub view wins


def test_s2_check_payloads_pair_mismatch_keeps_pair_as_reference() -> None:
    fixture = FIXTURES["freehand"]
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    item = plan.s2[21]  # opencode/Anomaly pair_mismatch with grobid:b6
    assert item.check is ReferenceCheckKind.PAIR_MISMATCH
    payloads = s2_check_payloads(plan, doc, item, stub_view=None)
    assert payloads.written_keys[0] == "grobid:b6"
    assert payloads.reference_json["title"] == "The open source AI coding agent"
    assert payloads.candidate_json is not None
    assert payloads.candidate_json["title"] == "Anomaly"


def test_grobid_check_payloads_artifact_check() -> None:
    fixture = FIXTURES["model_eats_stack"]
    plan = plan_for(fixture)
    gray = next(g for g in plan.grobid if g.check is not None)
    payloads = grobid_check_payloads(plan, gray)
    assert payloads.reference_json["grobid_key"] == f"grobid:{gray.key}"
    assert payloads.written_keys == [f"grobid:{gray.key}"]
    assert (payloads.candidate_json is None) == (gray.pair is None)


def test_check_input_items_round_trip_carries_new_fields() -> None:
    fixture = FIXTURES["freehand"]
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    payloads = s2_check_payloads(plan, doc, plan.s2[22], stub_view=None)

    class _Row:
        def __init__(self) -> None:
            self.item_key = "s2:22"
            self.reference_json = payloads.reference_json
            self.candidate_json = payloads.candidate_json

    (item,) = check_input_items([_Row()])
    assert item.reference.title == "The bitter lesson"
    assert item.reference.no_written_evidence is False
    assert len(item.reference.written_candidates) == len(
        payloads.reference_json["written_candidates"]
    )
    assert item.reference.written_candidates[0].title
    assert item.candidate is not None and item.candidate.title == "A bitter lesson."


# --- pure: the eval's wrong_link assertion and the prompt v2 ----------------------------------


def test_wrong_link_payload_report_all_ok() -> None:
    """Every ``wrong_link`` label's production check payload contains its ``same_as`` GROBID
    entry (or the no-written-evidence marker when there is no ``same_as``)."""
    report = wrong_link_payload_report()
    assert report["total"] == 11
    assert report["ok"], [r for r in report["items"] if not r["ok"]]
    modes = {f"{r['paper']} {r['item']}": r["mode"] for r in report["items"]}
    assert modes["agents_last_exam s2:19"] == "no-written-evidence"
    assert modes["freehand s2:22"] == "contains-same_as"


def test_eval_main_prints_wrong_link_report(capsys: pytest.CaptureFixture[str]) -> None:
    assert eval_main([]) == 0
    out = capsys.readouterr().out
    assert "wrong_link payload check (production builder): 11/11 ok" in out


def test_prompt_v3_renders_new_fields_and_stays_mock_compatible() -> None:
    from paperz.devtools.mock_llm import _parse_check_items

    inp = CheckReferencesInput(
        paper_title="Freehand: notes",
        paper_year=2026,
        items=(
            CheckReferencesItem(
                item_id="s2:22",
                reference=ReferenceView(
                    title="The bitter lesson",
                    authors=("Richard S Sutton",),
                    year=2019,
                    url="http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
                    source="grobid",
                    written_candidates=(
                        ReferenceView(
                            title="Removing context self-management", authors=("X",), year=2026
                        ),
                    ),
                    contexts=("Sutton's bitter lesson is central here.",),
                    strong_written_match=True,
                ),
                candidate=ReferenceView(
                    title="A bitter lesson.",
                    authors=("N. Whitman",),
                    year=1999,
                    ids={"doi": "10.1097/00001888-199901000-00001"},
                    source="s2",
                ),
            ),
            CheckReferencesItem(
                item_id="s2:19",
                reference=ReferenceView(
                    title=(
                        "The Twelfth International Conference on Learning "
                        "Representations, ICLR 2024"
                    ),
                    year=2024,
                    source="s2",
                    no_written_evidence=True,
                ),
                candidate=ReferenceView(
                    title=(
                        "The Twelfth International Conference on Learning "
                        "Representations, ICLR 2024"
                    ),
                    year=2024,
                    source="s2",
                ),
            ),
        ),
    )
    messages = render_check_references(CHECK_REFERENCES_TEMPLATE, inp)
    user = next(m["content"] for m in messages if m["role"] == "user")
    assert "other written entries that could be this" in user
    assert "- title: Removing context self-management;" in user
    assert "cited in text as:" in user
    assert "NO WRITTEN EVIDENCE" in user
    # the mock LLM's item parser still sees (reference title, candidate title) per item
    parsed = _parse_check_items(user)
    assert parsed[0] == ("s2:22", "The bitter lesson", "A bitter lesson.")
    assert parsed[1][0] == "s2:19"
    # and the v3 system prompt carries the R6c basis rules
    system = next(m["content"] for m in messages if m["role"] == "system")
    assert "basis = contradicting_written_entry" in system
    assert "basis = implausible_candidate" in system
    assert "ABSENCE of a matching written entry" in system
    assert "same-work-different-EDITION" in system
    # the strong-match flag renders on the reference side
    assert "STRONG WRITTEN MATCH" in user


# --- prompt seeding (0018 seeds v2 / ensure_defaults) ------------------------------------------


@pytest.mark.db
async def test_migration_seeded_check_references_v3_active(db_session: AsyncSession) -> None:
    """``make test`` runs ``alembic upgrade head``: 0018 seeds the ``check_references`` prompt
    directly at version 3 (the R6c prompt, folded in before 0018 was ever deployed), active."""
    rows = (
        await db_session.execute(
            sa.text(
                "SELECT version, active FROM prompt_templates "
                "WHERE task = 'check_references' ORDER BY version"
            )
        )
    ).all()
    assert rows == [(3, True)]


@pytest.mark.db
async def test_ensure_defaults_never_overwrites_a_user_edited_prompt(
    db_session: AsyncSession,
) -> None:
    """ensure_defaults re-inserts a deleted check_references row (version 3, active) and never
    overwrites a user-edited existing one."""
    await db_session.execute(
        sa.text(
            "UPDATE prompt_templates SET \"user\" = 'USER EDITED' "
            "WHERE task = 'check_references' AND version = 3"
        )
    )
    await ensure_defaults(db_session)
    row = (
        await db_session.execute(
            sa.text(
                'SELECT version, active, "user" FROM prompt_templates '
                "WHERE task = 'check_references'"
            )
        )
    ).all()
    assert row == [(3, True, "USER EDITED")]
    # a deleted row is re-inserted (version 2, active) - idempotently
    await db_session.execute(
        sa.text("DELETE FROM prompt_templates WHERE task = 'check_references'")
    )
    await ensure_defaults(db_session)
    await ensure_defaults(db_session)
    rows = (
        await db_session.execute(
            sa.text("SELECT version, active FROM prompt_templates WHERE task = 'check_references'")
        )
    ).all()
    assert rows == [(3, True)]


# --- database: the freehand link_check end to end ---------------------------------------------


async def _seed_freehand(
    db_session: AsyncSession,
) -> tuple[Paper, InMemoryBlobStore, InMemoryCacheRepo]:
    """The freehand fixture as a parsed library paper: TEI blob + ``paper_texts`` row + the S2
    edges (stubs + links) the resolve step would have stored + the S2 cache entry."""
    fixture = FIXTURES["freehand"]
    citing = await make_citing_paper(db_session, fixture)
    await _seed_s2_edges(db_session, citing, s2_refs(fixture))
    blob_store = InMemoryBlobStore()
    tei = TEI_WRAPPER.format(list_bibl=fixture["tei_list_bibl"]).encode("utf-8")
    key = (await blob_store.put(tei, namespace="tei", ext="xml")).key
    db_session.add(PaperText(paper_id=citing.id, tei_storage_key=key, grobid_version="0.9.1"))
    cache = InMemoryCacheRepo()
    payload = {
        "source": "s2",
        "ids": {"doi": None, "arxiv_id": "2612.02442", "s2_id": None, "pmid": None, "pmcid": None},
        "title": fixture["citing"]["title"],
        "references": [json.loads(json.dumps(r.model_dump())) for r in s2_refs(fixture)],
    }
    await cache.set(
        "s2:paper:arxiv:2612.02442",
        CachedResponse(
            status=200,
            body=json.dumps(payload),
            content_type="application/json",
            fetched_at=utcnow(),
        ),
        ttl_s=3600.0,
    )
    await db_session.flush()
    return citing, blob_store, cache


@pytest.mark.db
async def test_link_check_row_carries_the_written_reference(db_session: AsyncSession) -> None:
    """After the reconciliation, the freehand ``s2:22`` link_check row's reference side is the
    written GROBID entry (Sutton 2019), not the S2 entry itself."""
    citing, blob_store, cache = await _seed_freehand(db_session)
    report = await reconcile_paper(db_session, blob_store, cache, citing, apply=True)
    assert report.checks_recorded > 0
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == "s2:22")
    assert row.kind == ReferenceCheckKind.LINK_CHECK.value
    assert row.reference_json["title"] == "The bitter lesson"
    assert row.reference_json["authors"] == ["Richard S Sutton"]
    assert row.reference_json["year"] == 2019
    assert row.reference_json["grobid_key"] == "grobid:b4"
    assert row.reference_json["url"] == "http://www.incompleteideas.net/IncIdeas/BitterLesson.html"
    assert "written_candidates" in row.reference_json
    # the candidate is the linked stub (the 1999 medical editorial)
    assert row.candidate_json is not None
    assert row.candidate_json["title"] == "A bitter lesson."
    assert row.candidate_json["year"] == 1999
    assert row.citation_id is not None  # points at the linked edge
    # a re-run records the same payload: no change (idempotent)
    report2 = await reconcile_paper(db_session, blob_store, cache, citing, apply=True)
    assert report2.checks_recorded == 0
    rows2 = await pending_checks(db_session, citing.id)
    row2 = next(r for r in rows2 if r.item_key == "s2:22")
    assert row2.reference_json == row.reference_json


@pytest.mark.db
async def test_oracle_different_work_unlinks_and_keeps_one_written_edge(
    db_session: AsyncSession,
) -> None:
    """The oracle run on freehand: the wrong link is unlinked, the written reference survives as
    ONE raw edge (the former linked edge merged with the GROBID raw edge), and the decided row
    carries the verdict."""
    citing, _blob, _cache = await _seed_freehand(db_session)
    _doc, plan = await _run_reconciliation(db_session, citing, FIXTURES["freehand"])
    llm = FakeLlmClient(
        {
            LlmTask.CHECK_REFERENCES: oracle_responder(
                LABELS["freehand"], oracle_bases(FIXTURES["freehand"])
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
    assert not await pending_checks(db_session, citing.id)
    rows = (
        (
            await db_session.execute(
                select(ReferenceCheck).where(ReferenceCheck.citing_id == citing.id)
            )
        )
        .scalars()
        .all()
    )
    row = next(r for r in rows if r.item_key == "s2:22")
    assert row.state == ReferenceCheckState.DECIDED.value
    assert row.verdict == "different_work"
    edges = await edges_of(db_session, citing.id)
    # the wrong stub's edge is unlinked
    s2_item = plan.s2[22]
    from tests.reference_reconciliation_support import find_linked_edge_by_ids, papers_by_id

    papers = await papers_by_id(db_session, edges)
    linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
    assert linked is None or linked.cited_id is None
    # the written reference (grobid:b4) has exactly one edge, raw, with the written title
    b4 = next(g.ref for g in plan.grobid if g.key == "b4")
    matches = [
        e
        for e in edges
        if e.cited_id is None and raw_text_of(b4) and e.raw_reference == raw_text_of(b4)
    ]
    title_matches = [e for e in edges if e.cited_id is None and e.raw_title == "The bitter lesson"]
    assert len(matches) + len(title_matches) >= 1
    written_edges = [
        e
        for e in edges
        if e.cited_id is None
        and (
            e.raw_title == "The bitter lesson"
            or (raw_text_of(b4) and e.raw_reference == raw_text_of(b4))
        )
    ]
    assert len(written_edges) == 1, (
        f"expected one edge for the written reference, got {len(written_edges)}"
    )
    assert written_edges[0].raw_title == "The bitter lesson"
    assert written_edges[0].raw_year == 2019


@pytest.mark.db
async def test_pair_mismatch_different_work_splits_the_pair(
    db_session: AsyncSession,
) -> None:
    """R6b split semantics: ``different_work`` on a pair_mismatch keeps the S2 edge linked to its
    candidate (its own S2 data only), and the written reference keeps its own raw edge; the stub
    is not deleted."""
    citing, _blob, _cache = await _seed_freehand(db_session)
    _doc, plan = await _run_reconciliation(db_session, citing, FIXTURES["freehand"])
    # freehand s2:21 is a pair_mismatch (opencode vs the "Anomaly" entry, pair grobid:b6)
    s2_item = plan.s2[21]
    assert s2_item.check is ReferenceCheckKind.PAIR_MISMATCH
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == "s2:21")
    from tests.reference_reconciliation_support import find_linked_edge_by_ids, papers_by_id

    edges_before = await edges_of(db_session, citing.id)
    papers_before = await papers_by_id(db_session, edges_before)
    linked_before = find_linked_edge_by_ids(edges_before, s2_item.ref.ids, papers_before)
    assert linked_before is not None and linked_before.cited_id is not None
    cited_before = linked_before.cited_id
    papers_count_before = (
        await db_session.execute(select(sa.func.count()).select_from(Paper))
    ).scalar_one()

    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        work_kind="paper",
        confidence=0.9,
        reason="fake: different work",
        model="fake",
        prompt_version="simulation",
    )
    assert result.split is True and not result.unlinked
    edges_after = await edges_of(db_session, citing.id)
    papers_after = await papers_by_id(db_session, edges_after)
    linked_after = find_linked_edge_by_ids(edges_after, s2_item.ref.ids, papers_after)
    assert linked_after is not None and linked_after.cited_id == cited_before  # link kept
    # no GROBID fields of the other work on the linked edge
    assert linked_after.raw_title != "The open source AI coding agent"
    # the written reference (grobid:b6) has its own raw edge, as written
    b6 = next(g.ref for g in plan.grobid if g.key == "b6")
    written = [
        e
        for e in edges_after
        if e.cited_id is None
        and (e.raw_title == b6.title or (raw_text_of(b6) and e.raw_reference == raw_text_of(b6)))
    ]
    assert len(written) == 1 and written[0].raw_title == "The open source AI coding agent"
    # the stub was not deleted
    papers_count_after = (
        await db_session.execute(select(sa.func.count()).select_from(Paper))
    ).scalar_one()
    assert papers_count_after == papers_count_before
    # the check row is decided
    assert row.state == ReferenceCheckState.DECIDED.value and row.verdict == "different_work"


@pytest.mark.db
async def test_link_check_different_work_unlinks_the_s2_edge(db_session: AsyncSession) -> None:
    """``different_work`` on a link_check (the S2 link itself is wrong) unlinks the S2 edge, keeps
    the written reference as ONE raw edge (the written entry's edge folded in), and applies the
    stub-deletion rule."""
    citing, _blob, _cache = await _seed_freehand(db_session)
    _doc, plan = await _run_reconciliation(db_session, citing, FIXTURES["freehand"])
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == "s2:22")  # the "bitter lesson" link_check
    assert row.kind == ReferenceCheckKind.LINK_CHECK.value
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="contradicting_written_entry",  # allowed: the written entry is a strong match
        work_kind="paper",
        confidence=0.9,
        reason="fake: 1999 medical editorial is not the cited 2019 essay",
        model="fake",
        prompt_version="simulation",
    )
    assert result.unlinked is True and not result.split
    edges = await edges_of(db_session, citing.id)
    from tests.reference_reconciliation_support import find_linked_edge_by_ids, papers_by_id

    papers = await papers_by_id(db_session, edges)
    s2_item = plan.s2[22]
    linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
    assert linked is None or linked.cited_id is None  # the wrong S2 link is unlinked
    # the written reference survives as exactly one edge, raw, with the written title/year
    written = [e for e in edges if e.cited_id is None and e.raw_title == "The bitter lesson"]
    assert len(written) == 1
    assert written[0].raw_year == 2019
    assert written[0].raw_url == "http://www.incompleteideas.net/IncIdeas/BitterLesson.html"


@pytest.mark.db
async def test_fake_verdicts_on_every_pending_check_lose_no_s2_linked_citation(
    db_session: AsyncSession,
) -> None:
    """The integrator's live-run regression test: applying a fake ``different_work`` (and
    ``not_a_reference``) to EVERY pending check of a fixture paper must not lose any S2-linked
    citation, except the link_check edges (whose S2 link itself is judged wrong) and, R9, the
    pair_mismatch edges of a junk candidate (implausible basis, generic title, no arXiv id) -
    and never deletes another pair_mismatch stub."""
    for verdict, basis in (
        (ReferenceCheckVerdict.DIFFERENT_WORK, "implausible_candidate"),
        (ReferenceCheckVerdict.DIFFERENT_WORK, "contradicting_written_entry"),
        (ReferenceCheckVerdict.NOT_A_REFERENCE, None),
    ):
        citing, _blob, _cache = await _seed_freehand(db_session)
        await _run_reconciliation(db_session, citing, FIXTURES["freehand"])
        edges_before = await edges_of(db_session, citing.id)
        # snapshot the link state now: the ORM objects are mutated in place by apply_verdict
        linked_before = {e.cited_id for e in edges_before if e.cited_id is not None}
        rows = await pending_checks(db_session, citing.id)
        link_check_citations = {
            r.citation_id
            for r in rows
            if r.kind == ReferenceCheckKind.LINK_CHECK.value and r.citation_id
        }
        allowed = {
            e.cited_id
            for e in edges_before
            if e.id in link_check_citations and e.cited_id is not None
        }
        junk_citations = {
            r.citation_id
            for r in rows
            if r.kind != ReferenceCheckKind.LINK_CHECK.value
            and r.citation_id
            and is_junk_candidate(basis, dict(r.candidate_json or {}))
        }
        allowed |= {
            e.cited_id for e in edges_before if e.id in junk_citations and e.cited_id is not None
        }
        strong_citation_ids = {
            r.citation_id
            for r in rows
            if r.kind == ReferenceCheckKind.LINK_CHECK.value
            and r.citation_id
            and r.reference_json.get("grobid_key")
            and r.reference_json.get("strong_written_match")
        }
        strong_allowed = {
            e.cited_id
            for e in edges_before
            if e.id in strong_citation_ids and e.cited_id is not None
        }
        papers_before = (
            await db_session.execute(select(sa.func.count()).select_from(Paper))
        ).scalar_one()
        for r in rows:
            await apply_verdict(
                db_session,
                r,
                verdict=verdict,
                basis=basis,
                work_kind="other",
                confidence=1.0,
                reason="fake rehearsal verdict",
                model="fake",
                prompt_version="simulation",
            )
        await db_session.flush()
        edges_after = await edges_of(db_session, citing.id)
        linked_after = {e.cited_id for e in edges_after if e.cited_id is not None}
        lost = linked_before - linked_after
        assert lost <= allowed, f"{verdict.value}/{basis}: lost S2 links {lost - allowed}"
        if verdict is ReferenceCheckVerdict.NOT_A_REFERENCE:
            assert not lost, "not_a_reference must never remove a linked S2 citation"
        if basis == "contradicting_written_entry":
            # the guard: only link_checks whose payload presents a strong written title match
            # may unlink on this basis (freehand s2:22, the "bitter lesson")
            assert lost <= strong_allowed, (
                f"contradicting basis unlinked beyond the strong matches: {lost - strong_allowed}"
            )
        papers_after = (
            await db_session.execute(select(sa.func.count()).select_from(Paper))
        ).scalar_one()
        # no stub is deleted for a pair_mismatch/artifact split; only link_check unlinks may
        # delete their orphan stub
        assert papers_after >= papers_before - len(allowed)
        # every check was decided
        assert not await pending_checks(db_session, citing.id)
        await db_session.rollback()  # next verdict starts from the same seed


@pytest.mark.db
async def test_run_simulate_verdicts_applies_every_pending_check(db_session: AsyncSession) -> None:
    """``run(..., simulate_verdicts=...)`` applies the fake verdict to every pending check through
    the production apply_verdict path and reports the counts."""
    citing, blob_store, cache = await _seed_freehand(db_session)
    report = await run(
        db_session, blob_store, cache, apply=True, simulate_verdicts="different_work"
    )
    assert report.verdicts_simulated == report.checks_recorded > 0
    assert not await pending_checks(db_session, citing.id)
    rows = (
        (
            await db_session.execute(
                select(ReferenceCheck).where(ReferenceCheck.citing_id == citing.id)
            )
        )
        .scalars()
        .all()
    )
    assert rows and all(r.state == ReferenceCheckState.DECIDED.value for r in rows)
    assert all(r.model == "fake" for r in rows)
    # R6c: the default simulated basis is contradicting_written_entry - only the link_checks whose
    # payload presents a strong written title match (freehand s2:22, the "bitter lesson") unlink;
    # every other link_check keeps the link (verdict recorded only)
    strong_link_checks = [
        r
        for r in rows
        if r.kind == ReferenceCheckKind.LINK_CHECK.value
        and r.reference_json.get("grobid_key")
        and r.reference_json.get("strong_written_match")
    ]
    link_checks = [r for r in rows if r.kind == ReferenceCheckKind.LINK_CHECK.value]
    assert len(strong_link_checks) == 1  # freehand s2:22
    assert report.verdicts_link_kept == len(link_checks) - len(strong_link_checks)
    assert all(r.basis == "contradicting_written_entry" for r in rows)
