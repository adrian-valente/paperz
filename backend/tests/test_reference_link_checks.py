"""Tests for the written reference behind an S2 link check (``paperz.references.written``), the
``check_references`` prompt (v3, folded into migration 0018), the split semantics of
``different_work`` / ``not_a_reference`` in ``apply_verdict``, the ``--simulate-verdicts``
rehearsal flag, and the fixture sets' wrong_link payload assertion.

Pure tests run the production payload builders over the fixture sets - the private benchmark
(``tests/fixtures_private/reference_eval/``, params marked ``@pytest.mark.private_fixtures``)
and the public invented cases (``tests/fixtures/reference_cases/``); database tests seed the
showcase paper of each set (eval: ``freehand``, the live "bitter lesson" case; cases:
``harness_notes``, the invented "quiet grind" case) end to end: the link_check row carries the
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
    CASES_DIR,
    SETS,
    TEI_WRAPPER,
    edges_of,
    fixtures_of,
    labels_of,
    make_citing_paper,
    oracle_bases,
    oracle_responder,
    parsed_doc,
    plan_for,
    raw_text_of,
    s2_refs,
    set_by_name,
)
from tests.test_reference_eval import _run_reconciliation, _seed_s2_edges

FIXTURES = {s.name: fixtures_of(s.name) for s in SETS}
LABELS = {s.name: labels_of(s.name) for s in SETS}


def _fx(set_name: str, paper: str) -> dict[str, Any]:
    return FIXTURES[set_name][paper]


#: The showcase paper of each set (the fully labelled freehand analogue).
SHOWCASE_PARAMS = [
    pytest.param("cases", "harness_notes", id="cases:harness_notes"),
    pytest.param("eval", "freehand", id="eval:freehand", marks=pytest.mark.private_fixtures),
]

#: The wrong-link link_check whose payload carries the written GROBID entry as a strong title
#: match: (set, paper, s2 index, grobid key, reference title/authors/year/url, candidate
#: title/year).
LINK_CHECK_PARAMS = [
    pytest.param(
        "cases",
        "harness_notes",
        3,
        "b3",
        "The quiet grind",
        ["R. Vance"],
        2025,
        "https://essays.example.org/the-quiet-grind",
        "A quiet grind.",
        1999,
        id="cases",
    ),
    pytest.param(
        "eval",
        "freehand",
        22,
        "b4",
        "The bitter lesson",
        ["Richard S Sutton"],
        2019,
        "http://www.incompleteideas.net/IncIdeas/BitterLesson.html",
        "A bitter lesson.",
        1999,
        id="eval",
        marks=pytest.mark.private_fixtures,
    ),
]

#: The pair_mismatch sibling of each showcase paper: (set, paper, s2 index, grobid key,
#: reference title, candidate title).
PAIR_MISMATCH_PARAMS = [
    pytest.param(
        "cases",
        "harness_notes",
        7,
        "b7",
        "Anomaly detection in agent logs",
        "Anomaly detection",
        id="cases",
    ),
    pytest.param(
        "eval",
        "freehand",
        21,
        "b6",
        "The open source AI coding agent",
        "Anomaly",
        id="eval",
        marks=pytest.mark.private_fixtures,
    ),
]

#: The link_check with the explicit no-written-evidence marker: (set, paper, s2 index).
NO_EVIDENCE_PARAMS = [
    pytest.param("cases", "harness_notes", 12, id="cases"),
    pytest.param("eval", "agents_last_exam", 19, id="eval", marks=pytest.mark.private_fixtures),
]

#: A paper with a GROBID-side check item: (set, paper).
GRAY_PARAMS = [
    pytest.param("cases", "harness_notes", id="cases"),
    pytest.param("eval", "model_eats_stack", id="eval", marks=pytest.mark.private_fixtures),
]

#: The wrong_link payload report of each set: (set, total, pinned modes).
WRONG_LINK_REPORT_PARAMS = [
    pytest.param(
        "cases",
        4,
        {"harness_notes s2:12": "no-written-evidence", "harness_notes s2:3": "contains-same_as"},
        id="cases",
    ),
    pytest.param(
        "eval",
        11,
        {"agents_last_exam s2:19": "no-written-evidence", "freehand s2:22": "contains-same_as"},
        id="eval",
        marks=pytest.mark.private_fixtures,
    ),
]

#: The eval devtool's main output on each set: (set, argv, expected report line).
EVAL_MAIN_PARAMS = [
    pytest.param(
        "cases",
        [str(CASES_DIR)],
        "wrong_link payload check (production builder): 4/4 ok",
        id="cases",
    ),
    pytest.param(
        "eval",
        [],
        "wrong_link payload check (production builder): 11/11 ok",
        id="eval",
        marks=pytest.mark.private_fixtures,
    ),
]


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


#: The written-candidates floor/exclusion test per set: (set, paper, link_check s2 index,
#: its grobid key, the paired s2 index, the pair's grobid key).
CANDIDATES_PARAMS = [
    pytest.param("cases", "harness_notes", 3, "b3", 6, "b6", id="cases"),
    pytest.param(
        "eval", "freehand", 22, "b4", 21, "b6", id="eval", marks=pytest.mark.private_fixtures
    ),
]


@pytest.mark.parametrize(
    "set_name,paper,link_index,link_key,pair_index,pair_key", CANDIDATES_PARAMS
)
def test_written_candidates_top3_floor_and_exclusions(
    set_name: str,
    paper: str,
    link_index: int,
    link_key: str,
    pair_index: int,
    pair_key: str,
) -> None:
    plan = plan_for(_fx(set_name, paper))
    s2_item = plan.s2[link_index]  # the wrong-link link_check
    assert s2_item.check is ReferenceCheckKind.LINK_CHECK
    candidates = written_candidates_for(plan, s2_item)
    assert next(c.key for c in candidates) == link_key
    assert len(candidates) <= 3
    # the pair's own entry is excluded when given
    paired = plan.s2[pair_index]
    assert paired.pair is not None
    alts = written_candidates_for(plan, paired, exclude_key=paired.pair.grobid_key)
    assert pair_key not in {c.key for c in alts}


@pytest.mark.parametrize("set_name,paper", SHOWCASE_PARAMS)
def test_contexts_for_keys(set_name: str, paper: str) -> None:
    doc = parsed_doc(_fx(set_name, paper))
    # the fixture wrapper has no body mentions: no contexts, but the call is safe
    assert contexts_for_keys(doc, ["b4"]) == []


# --- pure: the production payload builders ----------------------------------------------------


@pytest.mark.parametrize(
    "set_name,paper,index,key,title,authors,year,url,cand_title,cand_year", LINK_CHECK_PARAMS
)
def test_s2_check_payloads_link_check_with_written_evidence(
    set_name: str,
    paper: str,
    index: int,
    key: str,
    title: str,
    authors: list[str],
    year: int,
    url: str,
    cand_title: str,
    cand_year: int,
) -> None:
    """The wrong-link link_check: the reference side is the written GROBID entry
    (with alternatives), the candidate the S2 entry - not the S2 entry compared with itself."""
    fixture = _fx(set_name, paper)
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    payloads = s2_check_payloads(plan, doc, plan.s2[index], stub_view=None)
    assert payloads.written_keys[0] == f"grobid:{key}"
    assert payloads.reference_json["title"] == title
    assert payloads.reference_json["grobid_key"] == f"grobid:{key}"
    assert payloads.reference_json["authors"] == authors
    assert payloads.reference_json["year"] == year
    assert "written_candidates" in payloads.reference_json
    assert "no_written_evidence" not in payloads.reference_json
    # no stub in the eval: the candidate is the S2 entry's own view
    assert payloads.candidate_json is not None
    assert payloads.candidate_json["title"] == cand_title
    assert payloads.candidate_json["year"] == cand_year


@pytest.mark.parametrize("set_name,paper,index", NO_EVIDENCE_PARAMS)
def test_s2_check_payloads_no_written_evidence_marker(
    set_name: str, paper: str, index: int
) -> None:
    """A link_check with no plausible written entry says so explicitly (and keeps the S2 entry's
    own contexts when it has any)."""
    fixture = _fx(set_name, paper)
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    item = plan.s2[index]  # the proceedings volume
    assert item.check is ReferenceCheckKind.LINK_CHECK
    payloads = s2_check_payloads(plan, doc, item, stub_view={"title": "stub", "source": "s2"})
    assert payloads.written_keys == []
    assert payloads.reference_json["no_written_evidence"] is True
    assert "written_candidates" not in payloads.reference_json
    assert payloads.candidate_json == {"title": "stub", "source": "s2"}  # the stub view wins


@pytest.mark.parametrize("set_name,paper,index,key,ref_title,cand_title", PAIR_MISMATCH_PARAMS)
def test_s2_check_payloads_pair_mismatch_keeps_pair_as_reference(
    set_name: str, paper: str, index: int, key: str, ref_title: str, cand_title: str
) -> None:
    fixture = _fx(set_name, paper)
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    item = plan.s2[index]  # the pair_mismatch with grobid:<key>
    assert item.check is ReferenceCheckKind.PAIR_MISMATCH
    payloads = s2_check_payloads(plan, doc, item, stub_view=None)
    assert payloads.written_keys[0] == f"grobid:{key}"
    assert payloads.reference_json["title"] == ref_title
    assert payloads.candidate_json is not None
    assert payloads.candidate_json["title"] == cand_title


@pytest.mark.parametrize("set_name,paper", GRAY_PARAMS)
def test_grobid_check_payloads_artifact_check(set_name: str, paper: str) -> None:
    plan = plan_for(_fx(set_name, paper))
    gray = next(g for g in plan.grobid if g.check is not None)
    payloads = grobid_check_payloads(plan, gray)
    assert payloads.reference_json["grobid_key"] == f"grobid:{gray.key}"
    assert payloads.written_keys == [f"grobid:{gray.key}"]
    assert (payloads.candidate_json is None) == (gray.pair is None)


@pytest.mark.parametrize(
    "set_name,paper,index,key,title,authors,year,url,cand_title,cand_year", LINK_CHECK_PARAMS
)
def test_check_input_items_round_trip_carries_new_fields(
    set_name: str,
    paper: str,
    index: int,
    key: str,
    title: str,
    authors: list[str],
    year: int,
    url: str,
    cand_title: str,
    cand_year: int,
) -> None:
    fixture = _fx(set_name, paper)
    doc = parsed_doc(fixture)
    plan = plan_for(fixture)
    payloads = s2_check_payloads(plan, doc, plan.s2[index], stub_view=None)

    class _Row:
        def __init__(self) -> None:
            self.item_key = f"s2:{index}"
            self.reference_json = payloads.reference_json
            self.candidate_json = payloads.candidate_json

    (item,) = check_input_items([_Row()])
    assert item.reference.title == title
    assert item.reference.no_written_evidence is False
    assert len(item.reference.written_candidates) == len(
        payloads.reference_json["written_candidates"]
    )
    assert item.reference.written_candidates[0].title
    assert item.candidate is not None and item.candidate.title == cand_title


# --- pure: the eval's wrong_link assertion and the prompt v2 ----------------------------------


@pytest.mark.parametrize("set_name,total,modes", WRONG_LINK_REPORT_PARAMS)
def test_wrong_link_payload_report_all_ok(set_name: str, total: int, modes: dict[str, str]) -> None:
    """Every ``wrong_link`` label's production check payload contains its ``same_as`` GROBID
    entry (or the no-written-evidence marker when there is no ``same_as``)."""
    report = wrong_link_payload_report(set_by_name(set_name).dir)
    assert report["total"] == total
    assert report["ok"], [r for r in report["items"] if not r["ok"]]
    actual_modes = {f"{r['paper']} {r['item']}": r["mode"] for r in report["items"]}
    for key, mode in modes.items():
        assert actual_modes[key] == mode


@pytest.mark.parametrize("set_name,argv,expected", EVAL_MAIN_PARAMS)
def test_eval_main_prints_wrong_link_report(
    capsys: pytest.CaptureFixture[str], set_name: str, argv: list[str], expected: str
) -> None:
    assert eval_main(argv) == 0
    out = capsys.readouterr().out
    assert expected in out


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


# --- database: the showcase link_check end to end ---------------------------------------------


@pytest.mark.parametrize("set_name,paper", SHOWCASE_PARAMS)
async def _seed_showcase(
    db_session: AsyncSession, set_name: str, paper: str
) -> tuple[Paper, InMemoryBlobStore, InMemoryCacheRepo]:
    """The showcase fixture as a parsed library paper: TEI blob + ``paper_texts`` row + the S2
    edges (stubs + links) the resolve step would have stored + the S2 cache entry."""
    fixture = _fx(set_name, paper)
    citing = await make_citing_paper(db_session, fixture)
    await _seed_s2_edges(db_session, citing, s2_refs(fixture))
    blob_store = InMemoryBlobStore()
    tei = TEI_WRAPPER.format(list_bibl=fixture["tei_list_bibl"]).encode("utf-8")
    key = (await blob_store.put(tei, namespace="tei", ext="xml")).key
    db_session.add(PaperText(paper_id=citing.id, tei_storage_key=key, grobid_version="0.9.1"))
    cache = InMemoryCacheRepo()
    payload = {
        "source": "s2",
        "ids": {
            "doi": fixture["citing"].get("doi"),
            "arxiv_id": fixture["citing"].get("arxiv_id"),
            "s2_id": fixture["citing"].get("s2_id"),
            "pmid": None,
            "pmcid": None,
        },
        "title": fixture["citing"]["title"],
        "references": [json.loads(json.dumps(r.model_dump())) for r in s2_refs(fixture)],
    }
    await cache.set(
        fixture["s2_cache_key"],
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
@pytest.mark.parametrize(
    "set_name,paper,index,key,title,authors,year,url,cand_title,cand_year", LINK_CHECK_PARAMS
)
async def test_link_check_row_carries_the_written_reference(
    db_session: AsyncSession,
    set_name: str,
    paper: str,
    index: int,
    key: str,
    title: str,
    authors: list[str],
    year: int,
    url: str,
    cand_title: str,
    cand_year: int,
) -> None:
    """After the reconciliation, the showcase link_check row's reference side is the
    written GROBID entry, not the S2 entry itself."""
    citing, blob_store, cache = await _seed_showcase(db_session, set_name, paper)
    report = await reconcile_paper(db_session, blob_store, cache, citing, apply=True)
    assert report.checks_recorded > 0
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == f"s2:{index}")
    assert row.kind == ReferenceCheckKind.LINK_CHECK.value
    assert row.reference_json["title"] == title
    assert row.reference_json["authors"] == authors
    assert row.reference_json["year"] == year
    assert row.reference_json["grobid_key"] == f"grobid:{key}"
    assert row.reference_json["url"] == url
    assert "written_candidates" in row.reference_json
    # the candidate is the linked stub (the wrong work sharing the title)
    assert row.candidate_json is not None
    assert row.candidate_json["title"] == cand_title
    assert row.candidate_json["year"] == cand_year
    assert row.citation_id is not None  # points at the linked edge
    # a re-run records the same payload: no change (idempotent)
    report2 = await reconcile_paper(db_session, blob_store, cache, citing, apply=True)
    assert report2.checks_recorded == 0
    rows2 = await pending_checks(db_session, citing.id)
    row2 = next(r for r in rows2 if r.item_key == f"s2:{index}")
    assert row2.reference_json == row.reference_json


@pytest.mark.db
@pytest.mark.parametrize(
    "set_name,paper,index,key,title,authors,year,url,cand_title,cand_year", LINK_CHECK_PARAMS
)
async def test_oracle_different_work_unlinks_and_keeps_one_written_edge(
    db_session: AsyncSession,
    set_name: str,
    paper: str,
    index: int,
    key: str,
    title: str,
    authors: list[str],
    year: int,
    url: str,
    cand_title: str,
    cand_year: int,
) -> None:
    """The oracle run on the showcase paper: the wrong link is unlinked, the written reference
    survives as ONE raw edge (the former linked edge merged with the GROBID raw edge), and the
    decided row carries the verdict."""
    citing, _blob, _cache = await _seed_showcase(db_session, set_name, paper)
    fixture = _fx(set_name, paper)
    _doc, plan = await _run_reconciliation(db_session, citing, fixture)
    llm = FakeLlmClient(
        {LlmTask.CHECK_REFERENCES: oracle_responder(LABELS[set_name][paper], oracle_bases(fixture))}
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
    row = next(r for r in rows if r.item_key == f"s2:{index}")
    assert row.state == ReferenceCheckState.DECIDED.value
    assert row.verdict == "different_work"
    edges = await edges_of(db_session, citing.id)
    # the wrong stub's edge is unlinked
    s2_item = plan.s2[index]
    from tests.reference_reconciliation_support import find_linked_edge_by_ids, papers_by_id

    papers = await papers_by_id(db_session, edges)
    linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
    assert linked is None or linked.cited_id is None
    # the written reference (grobid:<key>) has exactly one edge, raw, with the written title
    g = next(g.ref for g in plan.grobid if g.key == key)
    written_edges = [
        e
        for e in edges
        if e.cited_id is None
        and (e.raw_title == title or (raw_text_of(g) and e.raw_reference == raw_text_of(g)))
    ]
    assert len(written_edges) == 1, (
        f"expected one edge for the written reference, got {len(written_edges)}"
    )
    assert written_edges[0].raw_title == title
    assert written_edges[0].raw_year == year


@pytest.mark.db
@pytest.mark.parametrize("set_name,paper,index,key,ref_title,cand_title", PAIR_MISMATCH_PARAMS)
async def test_pair_mismatch_different_work_splits_the_pair(
    db_session: AsyncSession,
    set_name: str,
    paper: str,
    index: int,
    key: str,
    ref_title: str,
    cand_title: str,
) -> None:
    """R6b split semantics: ``different_work`` on a pair_mismatch keeps the S2 edge linked to its
    candidate (its own S2 data only), and the written reference keeps its own raw edge; the stub
    is not deleted."""
    citing, _blob, _cache = await _seed_showcase(db_session, set_name, paper)
    _doc, plan = await _run_reconciliation(db_session, citing, _fx(set_name, paper))
    # the showcase pair_mismatch (s2:<index>, pair grobid:<key>)
    s2_item = plan.s2[index]
    assert s2_item.check is ReferenceCheckKind.PAIR_MISMATCH
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == f"s2:{index}")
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
    assert linked_after.raw_title != ref_title
    # the written reference (grobid:<key>) has its own raw edge, as written
    g = next(g.ref for g in plan.grobid if g.key == key)
    written = [
        e
        for e in edges_after
        if e.cited_id is None
        and (e.raw_title == g.title or (raw_text_of(g) and e.raw_reference == raw_text_of(g)))
    ]
    assert len(written) == 1 and written[0].raw_title == ref_title
    # the stub was not deleted
    papers_count_after = (
        await db_session.execute(select(sa.func.count()).select_from(Paper))
    ).scalar_one()
    assert papers_count_after == papers_count_before
    # the check row is decided
    assert row.state == ReferenceCheckState.DECIDED.value and row.verdict == "different_work"


@pytest.mark.db
@pytest.mark.parametrize(
    "set_name,paper,index,key,title,authors,year,url,cand_title,cand_year", LINK_CHECK_PARAMS
)
async def test_link_check_different_work_unlinks_the_s2_edge(
    db_session: AsyncSession,
    set_name: str,
    paper: str,
    index: int,
    key: str,
    title: str,
    authors: list[str],
    year: int,
    url: str,
    cand_title: str,
    cand_year: int,
) -> None:
    """``different_work`` on a link_check (the S2 link itself is wrong) unlinks the S2 edge, keeps
    the written reference as ONE raw edge (the written entry's edge folded in), and applies the
    stub-deletion rule."""
    citing, _blob, _cache = await _seed_showcase(db_session, set_name, paper)
    _doc, plan = await _run_reconciliation(db_session, citing, _fx(set_name, paper))
    rows = await pending_checks(db_session, citing.id)
    row = next(r for r in rows if r.item_key == f"s2:{index}")  # the wrong-link link_check
    assert row.kind == ReferenceCheckKind.LINK_CHECK.value
    result = await apply_verdict(
        db_session,
        row,
        verdict=ReferenceCheckVerdict.DIFFERENT_WORK,
        basis="contradicting_written_entry",  # allowed: the written entry is a strong match
        work_kind="paper",
        confidence=0.9,
        reason="fake: the other work sharing the title is not the cited one",
        model="fake",
        prompt_version="simulation",
    )
    assert result.unlinked is True and not result.split
    edges = await edges_of(db_session, citing.id)
    from tests.reference_reconciliation_support import find_linked_edge_by_ids, papers_by_id

    papers = await papers_by_id(db_session, edges)
    s2_item = plan.s2[index]
    linked = find_linked_edge_by_ids(edges, s2_item.ref.ids, papers)
    assert linked is None or linked.cited_id is None  # the wrong S2 link is unlinked
    # the written reference survives as exactly one edge, raw, with the written title/year
    written = [e for e in edges if e.cited_id is None and e.raw_title == title]
    assert len(written) == 1
    assert written[0].raw_year == year
    assert written[0].raw_url == url


@pytest.mark.db
@pytest.mark.parametrize("set_name,paper", SHOWCASE_PARAMS)
async def test_fake_verdicts_on_every_pending_check_lose_no_s2_linked_citation(
    db_session: AsyncSession, set_name: str, paper: str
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
        citing, _blob, _cache = await _seed_showcase(db_session, set_name, paper)
        await _run_reconciliation(db_session, citing, _fx(set_name, paper))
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
            # may unlink on this basis (the showcase wrong-link link_check)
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
@pytest.mark.parametrize("set_name,paper", SHOWCASE_PARAMS)
async def test_run_simulate_verdicts_applies_every_pending_check(
    db_session: AsyncSession, set_name: str, paper: str
) -> None:
    """``run(..., simulate_verdicts=...)`` applies the fake verdict to every pending check through
    the production apply_verdict path and reports the counts."""
    citing, blob_store, cache = await _seed_showcase(db_session, set_name, paper)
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
    # payload presents a strong written title match (the showcase wrong-link link_check) unlink;
    # every other link_check keeps the link (verdict recorded only)
    strong_link_checks = [
        r
        for r in rows
        if r.kind == ReferenceCheckKind.LINK_CHECK.value
        and r.reference_json.get("grobid_key")
        and r.reference_json.get("strong_written_match")
    ]
    link_checks = [r for r in rows if r.kind == ReferenceCheckKind.LINK_CHECK.value]
    assert len(strong_link_checks) == 1  # the showcase wrong-link link_check
    assert report.verdicts_link_kept == len(link_checks) - len(strong_link_checks)
    assert all(r.basis == "contradicting_written_entry" for r in rows)
