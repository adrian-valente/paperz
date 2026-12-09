"""Unit tests: the parsing-artifact triage with real fixture cases
(``paperz.references.artifacts``), and the pairing rules (``paperz.references.pairing``).

Every case is a real labelled item of ``tests/fixtures/reference_eval`` (addressed by GROBID's
``xml:id`` / the S2 index), so the rules are pinned to the live failures."""

from typing import Any

import pytest

from paperz.references.artifacts import (
    ArtifactDecision,
    looks_like_contribution_list,
    looks_like_instruction_text,
    person_like_author,
    triage_grobid_reference,
)
from paperz.references.pairing import pair_references, s2_title_is_short_or_venue_like
from paperz.references.triage import plan_reconciliation
from tests.reference_reconciliation_support import (
    load_eval_fixtures,
    parsed_refs,
    plan_for,
    s2_refs,
)

FIXTURES = load_eval_fixtures()


def _ref(paper: str, key: str) -> Any:
    return next(r for r in parsed_refs(FIXTURES[paper]) if r.key == key)


# --- person-like author names -------------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [
        ("J Bai", True),
        ("Laura Calem", True),
        ("Anurag Arnab", True),
        ("Ludwig van Beethoven", True),
        ("R.J.", True),
        ("Smith-Jones", True),
        ("† Codex", False),
        ("+5", False),
        ("B ( Liu", False),
        ("Llava-Hr-X-13b ( Luo", False),
        ("C-Radiov", False),
        ("Pi", False),  # 2-char single token: a table cell, not a name
        ("A", False),
        ("Fsp Fcp Avg", True),  # name-shaped (caught by other rules)
        ("Videoprism-Lvt-L", True),  # name-shaped (caught by the no-title rule via author count)
    ],
)
def test_person_like_author(name: str, expected: bool) -> None:
    assert person_like_author(name) is expected


# --- title-shaped artifacts ----------------------------------------------------------------


def test_looks_like_contribution_list() -> None:
    assert looks_like_contribution_list(
        "Yiyou Sun 1 , Xinyang Han 1 , Weichen Zhang 1 , Yuanbo Pang 1"
    )
    assert looks_like_contribution_list("Patrick Bryant 12 , Carl Boettiger 1 , Yamini Rangan 13")
    assert not looks_like_contribution_list("Attention is all you need")
    assert not looks_like_contribution_list("Deep, Wide and Sparse")


def test_looks_like_instruction_text() -> None:
    assert looks_like_instruction_text("Do not mention DataAgentBench , traces , …")
    assert looks_like_instruction_text("Keep the instruction block between 120 and 450 words . …")
    assert looks_like_instruction_text(
        "Use only the sanctioned databases , execute the computation , and return …"
    )
    assert looks_like_instruction_text("Primary objective : maximize accuracy on unseen tasks")
    assert not looks_like_instruction_text("Attention is all you need")
    assert not looks_like_instruction_text(
        "Preferential attachment in graphs"
    )  # not an imperative start


# --- the triage, on real labelled items ------------------------------------------------------


@pytest.mark.parametrize(
    "paper,key,expected",
    [
        # results-table rows and model names (labelled not_a_reference): dropped
        ("freehand", "b31", ArtifactDecision.DROP),  # authors ['† Codex', '+5']
        ("freehand", "b33", ArtifactDecision.DROP),  # junk DOI dropped at parse, nothing left
        ("freehand", "b34", ArtifactDecision.DROP),  # 'Last Exam (N = 105) GPT-6-astra'
        ("freehand", "b37", ArtifactDecision.DROP),  # 'Claude Opus 5.5 Claude Code † +4'
        ("freehand", "b44", ArtifactDecision.DROP),  # section text '4 Controlled Ablations …'
        ("clipstral", "b123", ArtifactDecision.DROP),  # 'SigLIP2-g TIPSv2-L TIPSv2-g VideoPrism'
        ("clipstral", "b126", ArtifactDecision.DROP),  # author 'C-Radiov', no title
        ("clipstral", "b130", ArtifactDecision.DROP),  # author 'Videoprism-Lvt-L', no title
        ("divide_conquer_combine", "b59", ArtifactDecision.DROP),  # 'Fsp Fcp Avg'
        ("divide_conquer_combine", "b62", ArtifactDecision.DROP),  # year + one real surname + junk
        ("divide_conquer_combine", "b64", ArtifactDecision.DROP),  # 'Llava-Hr-X-13b ( Luo'
        # appendix prompt text (labelled not_a_reference): dropped
        ("model_eats_stack", "b24", ArtifactDecision.DROP),
        ("model_eats_stack", "b31", ArtifactDecision.DROP),
        ("model_eats_stack", "b34", ArtifactDecision.DROP),
        # author-contribution lists (labelled not_a_reference): dropped
        ("agents_last_exam", "b56", ArtifactDecision.DROP),
        ("agents_last_exam", "b57", ArtifactDecision.DROP),
        ("agents_last_exam", "b58", ArtifactDecision.DROP),
        # subject-list rows of c_eval (title == venue, no identity): dropped
        ("c_eval", "b44", ArtifactDecision.DROP),
        ("c_eval", "b71", ArtifactDecision.DROP),
        # genuine references whose title GROBID lost: kept (authors / arXiv id)
        ("divide_conquer_combine", "b2", ArtifactDecision.KEEP),  # 'J Bai, S Bai, Y Chu'
        ("divide_conquer_combine", "b7", ArtifactDecision.KEEP),
        ("divide_conquer_combine", "b10", ArtifactDecision.KEEP),
        ("clipstral", "b0", ArtifactDecision.KEEP),  # many authors, no title
        ("clipstral", "b76", ArtifactDecision.KEEP),  # authors + year + arXiv
        ("clipstral", "b81", ArtifactDecision.KEEP),
        # genuine references with full metadata: kept
        ("freehand", "b0", ArtifactDecision.KEEP),  # title + authors + URL
        ("model_eats_stack", "b0", ArtifactDecision.KEEP),
        # borderline: a plausible title with no other identity -> the LLM check
        ("freehand", "b45", ArtifactDecision.GRAY),
    ],
)
def test_triage_on_real_items(paper: str, key: str, expected: ArtifactDecision) -> None:
    assert triage_grobid_reference(_ref(paper, key)) is expected


def test_clean_control_loses_nothing() -> None:
    """``bat_mers_mutations`` is the clean control (every reference genuine): nothing is
    dropped, nothing is routed to the check."""
    plan = plan_for(FIXTURES["bat_mers_mutations"])
    assert plan.grobid
    assert all(not item.drop for item in plan.grobid)
    assert not plan.checks


# --- pairing rules --------------------------------------------------------------------------


def test_pairing_by_identifier() -> None:
    plan = plan_for(FIXTURES["freehand"])
    pairs = {p.s2_index: p for p in plan.pairs}
    # freehand s2:1 pairs with grobid b10 by arXiv id (labelled reference + same_as)
    pair = pairs.get(1)
    assert pair is not None and pair.grobid_key == "b10" and pair.how == "id" and pair.agree


def test_pairing_author_overlap_react() -> None:
    """ReAct appears in S2 as 'LANGUAGE MODELS' with the same authors as GROBID's full entry:
    the pair is deterministic (agree), not a check."""
    plan = plan_for(FIXTURES["agents_last_exam"])
    pair = next(p for p in plan.pairs if p.s2_index == 11)  # s2:11 'LANGUAGE MODELS'
    assert pair.how == "author_overlap" and pair.agree and pair.grobid_key == "b51"


def test_pairing_subtitle_prefix_deepcoder() -> None:
    """GROBID dropped the 'DeepCoder:' prefix: the subtitle cross-match pairs them."""
    fx = FIXTURES["codex_humaneval"]
    pairs = pair_references(parsed_refs(fx), s2_refs(fx))
    pair = next(p for p in pairs if p.s2_index == 66)  # s2:66 DeepCoder
    assert pair.how in ("title",) and pair.agree


def test_pairing_same_title_different_authors_is_mismatch() -> None:
    """'The technology trap': Frey 2019 book vs Gewin 2005 article - same title, different
    authors and years: a mismatch pair (routed to the check)."""
    fx = FIXTURES["codex_humaneval"]
    plan = plan_reconciliation(parsed_refs(fx), s2_refs(fx))
    item = plan.s2[92]
    assert item.pair is not None and item.pair.grobid_key == "b39"
    assert item.pair.agree is False and item.check is not None


def test_pairing_exact_title_mangled_authors_agrees() -> None:
    """scaling_laws: exact-title duplicate with a mangled GROBID author list ('Ydy + 19]
    Zhilin') and the same year: still agrees (not a check)."""
    fx = FIXTURES["scaling_laws"]
    plan = plan_reconciliation(parsed_refs(fx), s2_refs(fx))
    item = plan.s2[5]  # XLNet
    assert item.pair is not None and item.pair.agree is True and item.check is None


def test_pairing_short_title_cursor_is_mismatch() -> None:
    fx = FIXTURES["agents_last_exam"]
    plan = plan_reconciliation(parsed_refs(fx), s2_refs(fx))
    item = plan.s2[23]  # 'Cursor' 2009 K. Ross
    assert item.pair is not None and item.pair.how == "short_title" and not item.pair.agree
    assert item.check is not None


def test_s2_title_short_or_venue_like() -> None:
    assert s2_title_is_short_or_venue_like("Google")
    assert s2_title_is_short_or_venue_like("Cursor")
    assert s2_title_is_short_or_venue_like("Anomaly")
    assert s2_title_is_short_or_venue_like(
        "The Twelfth International Conference on Learning Representations, ICLR 2024, Vienna"
    )
    assert s2_title_is_short_or_venue_like(
        "This paper is included in the Proceedings of the 16th USENIX"
    )
    assert s2_title_is_short_or_venue_like("The U.S. National Science Foundation")
    assert not s2_title_is_short_or_venue_like("Attention is all you need")
    assert not s2_title_is_short_or_venue_like("Learning autocompletion from real-world datasets")


# --- fix3: the title-less pairing rule (strict author rule) --------------------------------

from paperz.contracts.parsing import ParsedReference  # noqa: E402
from paperz.contracts.sources import ExternalIds, SourceRef  # noqa: E402


def _g(
    key: str,
    title: str | None,
    authors: list[str],
    year: int | None = None,
    doi: str | None = None,
    arxiv_id: str | None = None,
) -> ParsedReference:
    return ParsedReference(
        key=key, title=title, authors=authors, year=year, doi=doi, arxiv_id=arxiv_id
    )


def _s(
    title: str | None,
    authors: list[str],
    year: int | None = None,
    doi: str | None = None,
    s2: str | None = None,
) -> SourceRef:
    return SourceRef(
        ids=ExternalIds(doi=doi, s2_id=s2), title=title, authors=authors, year=year, raw=title
    )


def test_titleless_pairs_on_strict_author_rule() -> None:
    """A title-less GROBID entry pairs (and agrees) with the unique S2 entry that shares the
    first author, a compatible year and >= 50% of the shorter author list."""
    g = _g("b1", None, ["Lianmin Zheng", "Zhuohan Li", "Hao Zhang", "Yonghao Zhuang"], 2022)
    s2 = [
        _s(
            "Alpa: automating inter-operator parallelization",
            ["Lianmin Zheng", "Zhuohan Li", "Hao Zhang", "Yonghao Zhuang", "Lianmin Zheng"],
            2022,
            doi="10.48550/arxiv.2201.12023",
        )
    ]
    pairs = pair_references([g], s2)
    assert len(pairs) == 1 and pairs[0].agree and pairs[0].how == "author_overlap"


def test_titleless_common_surname_does_not_agree() -> None:
    """SegCLIP vs LLaVA (live case): both have 'Wu', the titles are usable on both sides - the
    pair may form as a mismatch for the check but never agrees (would merge different works)."""
    g = _g(
        "b53",
        "SegCLIP: Patch aggregation with learnable centers",
        ["Huaishao Luo", "Junwei Bao", "Youzheng Wu", "Xiaodong He"],
        2023,
    )
    s2 = [
        _s(
            "Visual Instruction Tuning",
            ["Haotian Liu", "Chun-Yuan Li", "Qingyang Wu", "Yong Jae Lee"],
            2023,
            doi="10.48550/arxiv.2304.08485",
        ),
        _s(
            "SegCLIP: Patch Aggregation with Learnable Centers",
            ["Huaishao Luo", "Junwei Bao", "You-Zheng Wu", "Xiao-Dong He"],
            2022,
            doi="10.48550/arxiv.2211.14813",
        ),
    ]
    pairs = pair_references([g], s2)
    by_s2 = {p.s2_index: p for p in pairs}
    # the title pair agrees; the LLaVA entry (a single shared surname, usable titles on both
    # sides) never forms an agreeing pair
    assert by_s2[1].agree and by_s2[1].how == "title"
    assert all(not p.agree for p in pairs if p.s2_index == 0)


def test_titleless_huge_author_list_does_not_agree() -> None:
    """A huge collaboration list (Llama 3 style) sharing a common surname with a short list
    must not agree: the first authors differ and the shorter list is not >= 50% shared."""
    llama3 = [f"Author {i} Teammember" for i in range(60)] + ["Meta Team"]
    g = _g("b1", None, llama3, 2024)
    s2 = [
        _s(
            "Masked Autoencoders Are Scalable Vision Learners",
            ["Kaiming He", "Xinlei Chen", "Saining Xie", "Yanghao Li"],
            2022,
            doi="10.48550/arxiv.2111.06377",
        )
    ]
    pairs = pair_references([g], s2)
    assert all(not p.agree for p in pairs)


def test_titleless_multiple_candidates_is_not_unique() -> None:
    """When several S2 entries strictly match a title-less GROBID entry (same first author,
    >= 50% overlap), none of them is the unique candidate - no deterministic agreement."""
    g = _g("b1", None, ["A Young", "B Chen", "C Li", "C Huang", "G Zhang"], None)
    s2 = [
        _s("Paper One", ["A Young", "B Chen", "C Li", "C Huang", "G Zhang"], 2024, doi="10.1/one"),
        _s("Paper Two", ["A Young", "B Chen", "C Li", "C Huang", "G Zhang"], 2024, doi="10.1/two"),
    ]
    pairs = pair_references([g], s2)
    assert pairs and all(not p.agree for p in pairs)


def test_titleless_year_contradiction_blocks_agreement() -> None:
    """Compatible-year is part of the strict rule: 2019 vs 2005 blocks the agreement."""
    g = _g("b1", None, ["Jeffrey Zhao", "Dian Yu", "Nan Du"], 2019)
    s2 = [_s("LANGUAGE MODELS", ["Jeffrey Zhao", "Dian Yu", "Nan Du"], 2005, doi="10.1/x")]
    pairs = pair_references([g], s2)
    assert all(not p.agree for p in pairs)


def test_titleless_pairs_on_identifier() -> None:
    """A title-less GROBID entry with an arXiv id pairs on the identifier (tier 1) regardless of
    authors."""
    g = _g("b1", None, ["Someone Else"], 2020, doi="10.48550/arxiv.2201.12023")
    s2 = [_s("Alpa", ["Lianmin Zheng", "Zhuohan Li"], 2022, doi="10.48550/arxiv.2201.12023")]
    pairs = pair_references([g], s2)
    assert len(pairs) == 1 and pairs[0].agree and pairs[0].how == "id"


def test_damaged_short_allcaps_title_agrees_author_overlap() -> None:
    """ReAct-style damaged S2 record ('LANGUAGE MODELS', all-caps short fragment) still agrees
    through the strict author rule; a real short title ('Visual Instruction Tuning') does not
    count as damaged."""
    from paperz.references.pairing import _title_is_damaged

    assert _title_is_damaged("LANGUAGE MODELS")
    assert _title_is_damaged("This paper is included in the Proceedings of the 16th USENIX")
    assert _title_is_damaged(None)
    assert not _title_is_damaged("Visual Instruction Tuning")
    assert not _title_is_damaged("ReAct: Synergizing reasoning and acting in language models")
    g = _g(
        "b51",
        "ReAct: Synergizing reasoning and acting in language models",
        ["Shunyu Yao", "Jeffrey Zhao", "Dian Yu", "Nan Du"],
        2023,
    )
    s2 = [
        _s(
            "LANGUAGE MODELS",
            ["Jeffrey Zhao", "Dian Yu", "Nan Du", "I. Shafran"],
            2023,
            doi="10.1/y",
        )
    ]
    pairs = pair_references([g], s2)
    assert len(pairs) == 1 and pairs[0].agree and pairs[0].how == "author_overlap"
