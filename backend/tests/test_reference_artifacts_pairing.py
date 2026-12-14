"""Unit tests: the parsing-artifact triage with real fixture cases
(``paperz.references.artifacts``), and the pairing rules (``paperz.references.pairing``).

Every case is a labelled item of a reference fixture set - the private benchmark
(``tests/fixtures_private/reference_eval/``, addressed by GROBID's ``xml:id`` / the S2 index,
params marked ``@pytest.mark.private_fixtures``) or the public invented set
(``tests/fixtures/reference_cases/``) - so the rules are pinned to the live failures and to
their invented counterparts."""

from typing import Any

import pytest

from paperz.references.artifacts import (
    ArtifactDecision,
    kept_by_year_venue_rule,
    looks_like_contribution_list,
    looks_like_instruction_text,
    person_like_author,
    triage_grobid_reference,
)
from paperz.references.pairing import pair_references, s2_title_is_short_or_venue_like
from paperz.references.triage import plan_reconciliation
from tests.reference_reconciliation_support import fixtures_of, parsed_refs, plan_for, s2_refs


def _fx(set_name: str, paper: str) -> dict[str, Any]:
    return fixtures_of(set_name)[paper]


def _ref(set_name: str, paper: str, key: str) -> Any:
    return next(r for r in parsed_refs(_fx(set_name, paper)) if r.key == key)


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


# --- the triage, on the labelled items of both fixture sets ---------------------------------


#: (paper, key, expected) triage decisions of the private benchmark's real labelled items.
_EVAL_TRIAGE: list[tuple[str, str, ArtifactDecision]] = [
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
]

#: (paper, key, expected) triage decisions of the public invented set's labelled items.
_CASES_TRIAGE: list[tuple[str, str, ArtifactDecision]] = [
    # results-table rows and model names: dropped
    ("harness_notes", "b11", ArtifactDecision.DROP),  # authors ['† Spark', '+5']
    ("harness_notes", "b12", ArtifactDecision.DROP),  # junk DOI dropped at parse, nothing left
    ("harness_notes", "b13", ArtifactDecision.DROP),  # 'Last Exam (N = 105) Spark-6-astra'
    # appendix prompt text: dropped
    ("harness_notes", "b14", ArtifactDecision.DROP),
    # section text: dropped
    ("harness_notes", "b15", ArtifactDecision.DROP),
    # author-contribution list parsed as a title: dropped
    ("harness_notes", "b16", ArtifactDecision.DROP),
    # subject-list row (title == venue, no identity): dropped
    ("harness_notes", "b17", ArtifactDecision.DROP),
    # genuine references whose title GROBID lost: kept (authors / arXiv id)
    ("harness_notes", "b8", ArtifactDecision.KEEP),  # three authors, no title
    ("harness_notes", "b9", ArtifactDecision.KEEP),  # one author + arXiv id
    # genuine references with full metadata: kept
    ("harness_notes", "b0", ArtifactDecision.KEEP),  # title + authors + URL
    ("harness_notes", "b2", ArtifactDecision.KEEP),  # title + authors + DOI + arXiv
    # borderline: a plausible title with no other identity -> the LLM check
    ("harness_notes", "b18", ArtifactDecision.GRAY),
]

TRIAGE_PARAMS = [
    *(
        pytest.param(
            "eval",
            paper,
            key,
            expected,
            id=f"eval:{paper}:{key}",
            marks=pytest.mark.private_fixtures,
        )
        for paper, key, expected in _EVAL_TRIAGE
    ),
    *(
        pytest.param("cases", paper, key, expected, id=f"cases:{paper}:{key}")
        for paper, key, expected in _CASES_TRIAGE
    ),
]


@pytest.mark.parametrize("set_name,paper,key,expected", TRIAGE_PARAMS)
def test_triage_on_real_items(
    set_name: str, paper: str, key: str, expected: ArtifactDecision
) -> None:
    assert triage_grobid_reference(_ref(set_name, paper, key)) is expected


def test_numeric_table_row_dropped_at_parse_time() -> None:
    """A numeric table row never reaches the parser's reference list (dropped at extraction
    time, before the triage)."""
    refs = parsed_refs(_fx("cases", "harness_notes"))
    assert not any(r.key == "b19" for r in refs)


#: The clean control of each set: (set, paper).
CLEAN_CONTROL_PARAMS = [
    pytest.param("cases", "clean_control", id="cases:clean_control"),
    pytest.param(
        "eval",
        "bat_mers_mutations",
        id="eval:bat_mers_mutations",
        marks=pytest.mark.private_fixtures,
    ),
]


@pytest.mark.parametrize("set_name,paper", CLEAN_CONTROL_PARAMS)
def test_clean_control_loses_nothing(set_name: str, paper: str) -> None:
    """The clean control of the set (every reference genuine): nothing is
    dropped, nothing is routed to the check."""
    plan = plan_for(_fx(set_name, paper))
    assert plan.grobid
    assert all(not item.drop for item in plan.grobid)
    assert not plan.checks


# --- pairing rules --------------------------------------------------------------------------


#: Pairing by identifier: (set, paper, s2 index, grobid key) - the pair is an id pair and agrees.
ID_PAIR_PARAMS = [
    pytest.param("cases", "harness_notes", 4, "b4", id="cases"),
    pytest.param("eval", "freehand", 1, "b10", id="eval", marks=pytest.mark.private_fixtures),
]


@pytest.mark.parametrize("set_name,paper,s2_index,grobid_key", ID_PAIR_PARAMS)
def test_pairing_by_identifier(set_name: str, paper: str, s2_index: int, grobid_key: str) -> None:
    plan = plan_for(_fx(set_name, paper))
    pairs = {p.s2_index: p for p in plan.pairs}
    # the s2 entry pairs with its grobid counterpart by arXiv id (labelled reference + same_as)
    pair = pairs.get(s2_index)
    assert pair is not None and pair.grobid_key == grobid_key and pair.how == "id" and pair.agree


#: Author-overlap pairing of a title-less/damaged entry: (set, paper, s2 index, grobid key).
AUTHOR_PAIR_PARAMS = [
    pytest.param("cases", "harness_notes", 8, "b8", id="cases"),
    pytest.param(
        "eval", "agents_last_exam", 11, "b51", id="eval", marks=pytest.mark.private_fixtures
    ),
]


@pytest.mark.parametrize("set_name,paper,s2_index,grobid_key", AUTHOR_PAIR_PARAMS)
def test_pairing_author_overlap(set_name: str, paper: str, s2_index: int, grobid_key: str) -> None:
    """An S2 entry pairs with the GROBID entry sharing its authors (the ReAct case: a damaged
    all-caps S2 title; the invented case: a title-less GROBID entry): the pair is deterministic
    (agree), not a check."""
    plan = plan_for(_fx(set_name, paper))
    pair = next(p for p in plan.pairs if p.s2_index == s2_index)
    assert pair.how == "author_overlap" and pair.agree and pair.grobid_key == grobid_key


#: Subtitle cross-match (GROBID dropped the "Prefix:" part of the title): (set, paper, s2 index).
SUBTITLE_PAIR_PARAMS = [
    pytest.param("cases", "harness_notes", 16, id="cases"),
    pytest.param("eval", "codex_humaneval", 66, id="eval", marks=pytest.mark.private_fixtures),
]


@pytest.mark.parametrize("set_name,paper,s2_index", SUBTITLE_PAIR_PARAMS)
def test_pairing_subtitle_prefix(set_name: str, paper: str, s2_index: int) -> None:
    """GROBID dropped the ``"DeepCoder:"``-style prefix (the invented case: the S2 subtitle
    ``": a replication study"``): the subtitle cross-match pairs them."""
    fx = _fx(set_name, paper)
    pairs = pair_references(parsed_refs(fx), s2_refs(fx))
    pair = next(p for p in pairs if p.s2_index == s2_index)
    assert pair.how in ("title",) and pair.agree


#: Same title, different authors/years -> mismatch pair: (set, paper, s2 index, grobid key).
MISMATCH_PAIR_PARAMS = [
    pytest.param("cases", "harness_notes", 6, "b6", id="cases"),
    pytest.param(
        "eval", "codex_humaneval", 92, "b39", id="eval", marks=pytest.mark.private_fixtures
    ),
]


@pytest.mark.parametrize("set_name,paper,s2_index,grobid_key", MISMATCH_PAIR_PARAMS)
def test_pairing_same_title_different_authors_is_mismatch(
    set_name: str, paper: str, s2_index: int, grobid_key: str
) -> None:
    """'The technology trap' (eval: Frey 2019 book vs Gewin 2005 article; cases: 'The caching
    illusion') - same title, different authors and years: a mismatch pair (routed to the
    check)."""
    plan = plan_reconciliation(parsed_refs(_fx(set_name, paper)), s2_refs(_fx(set_name, paper)))
    item = plan.s2[s2_index]
    assert item.pair is not None and item.pair.grobid_key == grobid_key
    assert item.pair.agree is False and item.check is not None


#: Exact-title duplicate with a mangled author list still agrees: (set, paper, s2 index).
EXACT_DUP_PARAMS = [
    pytest.param("cases", "harness_notes", 5, id="cases"),
    pytest.param("eval", "scaling_laws", 5, id="eval", marks=pytest.mark.private_fixtures),
]


@pytest.mark.parametrize("set_name,paper,s2_index", EXACT_DUP_PARAMS)
def test_pairing_exact_title_mangled_authors_agrees(
    set_name: str, paper: str, s2_index: int
) -> None:
    """Exact-title duplicate with a mangled GROBID author list ('Ydy + 19]' for 'Zhilin Qao' in
    the invented case, 'Ydy + 19] Zhilin' for 'Zhilin Yang' in the real one) and the same year:
    still agrees (not a check)."""
    plan = plan_reconciliation(parsed_refs(_fx(set_name, paper)), s2_refs(_fx(set_name, paper)))
    item = plan.s2[s2_index]
    assert item.pair is not None and item.pair.agree is True and item.check is None


#: Short-title pairing is always a mismatch: (set, paper, s2 index).
SHORT_TITLE_PARAMS = [
    pytest.param("cases", "harness_notes", 7, id="cases"),
    pytest.param("eval", "agents_last_exam", 23, id="eval", marks=pytest.mark.private_fixtures),
]


@pytest.mark.parametrize("set_name,paper,s2_index", SHORT_TITLE_PARAMS)
def test_pairing_short_title_is_mismatch(set_name: str, paper: str, s2_index: int) -> None:
    plan = plan_reconciliation(parsed_refs(_fx(set_name, paper)), s2_refs(_fx(set_name, paper)))
    item = plan.s2[s2_index]  # eval: 'Cursor' 2009 K. Ross; cases: 'Anomaly detection'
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


# --- R3: the year+venue rule with a single name-shaped author (the Martin 1988 case) -----------


def _ref_fields(**kwargs: Any) -> Any:
    from paperz.contracts.parsing import ParsedReference

    return ParsedReference(key="b0", **kwargs)


def test_triage_keeps_year_venue_even_when_single_author_fails_person_like() -> None:
    """The Martin 1988 case: "K A C Martin" (four tokens) fails :func:`person_like_author`, but
    a reference with a year and a venue and a name-shaped author is a real reference — the
    title-less PNAS-style bibliography entries all look like this."""
    ref = _ref_fields(
        title=None,
        authors=["K A C Martin"],
        year=1988,
        venue="Q. J. Exp. Physiol.",
        volume="73",
        first_page="637",
        last_page="702",
    )
    assert triage_grobid_reference(ref) is ArtifactDecision.KEEP
    # an initial list plus surname in several shapes
    assert (
        triage_grobid_reference(
            _ref_fields(authors=["J R Hartley"], year=1990, venue="J. Physiol.")
        )
        is ArtifactDecision.KEEP
    )


def test_triage_table_row_near_miss_with_year_and_venue_is_still_dropped() -> None:
    """The near miss: a table row that carries a year and a venue but whose single "author" is
    a table cell (a symbol, a digit run, a model tag) — not a name-shaped author — is still
    dropped, and so is a year+venue row with no author at all."""
    for bad_author in ("\u2020 Codex", "+5", "C-Radiov", "Llava-Hr-X-13b ( Luo", "Pi"):
        ref = _ref_fields(authors=[bad_author], year=2024, venue="Results Table 3", volume="1")
        assert triage_grobid_reference(ref) is ArtifactDecision.DROP, bad_author
    # no author at all, but a year and a venue: still dropped
    assert (
        triage_grobid_reference(_ref_fields(authors=[], year=2024, venue="Nature"))
        is ArtifactDecision.DROP
    )
    # no venue: the year alone does not keep a single non-person author
    assert (
        triage_grobid_reference(_ref_fields(authors=["K A C Martin"], year=1988, venue=None))
        is ArtifactDecision.DROP
    )


def test_kept_by_year_venue_rule_is_exactly_the_rescued_branch() -> None:
    """The helper the reference-details backfill uses: True only for a title-less reference
    that nothing but the year+venue rule keeps (the references the earlier triage dropped)."""
    martin = _ref_fields(authors=["K A C Martin"], year=1988, venue="Q. J. Exp. Physiol.")
    assert kept_by_year_venue_rule(martin) is True
    # kept by another rule, so never dropped before: two person-like authors, a title, a raw
    # string, a URL or an identifier
    assert not kept_by_year_venue_rule(
        _ref_fields(authors=["D H Hubel", "T N Wiesel"], year=1962, venue="J. Physiol.")
    )
    assert not kept_by_year_venue_rule(
        _ref_fields(title="A titled reference", authors=["K A C Martin"], year=1988, venue="X")
    )
    assert not kept_by_year_venue_rule(
        _ref_fields(
            raw="K. A. C. Martin (1988) Q J Exp Physiol 73",
            authors=["K A C Martin"],
            year=1988,
            venue="Q. J. Exp. Physiol.",
        )
    )
    assert not kept_by_year_venue_rule(
        _ref_fields(url="https://example.org/x", authors=["K A C Martin"], year=1988, venue="X")
    )
    assert not kept_by_year_venue_rule(
        _ref_fields(doi="10.1234/abcd", authors=["K A C Martin"], year=1988, venue="X")
    )
    # still dropped: no venue, no year, or no name-shaped author
    assert not kept_by_year_venue_rule(_ref_fields(authors=["K A C Martin"], year=1988))
    assert not kept_by_year_venue_rule(_ref_fields(authors=["K A C Martin"], venue="X"))
    assert not kept_by_year_venue_rule(_ref_fields(authors=["+5"], year=2024, venue="Table 3"))
