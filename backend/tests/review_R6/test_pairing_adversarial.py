"""Review tests (R6): pairing must never merge two *different* works, while years stay weak.

The task spec names these cases explicitly: "The fifth PASCAL..." vs "The seventh PASCAL...",
same-author different papers, preprint vs journal versions with different titles; and
"years are weak but not ignored when titles are generic".
"""

from paperz.contracts.parsing import ParsedReference
from paperz.contracts.sources import ExternalIds, SourceRef
from paperz.pipeline.references import canonical_title, title_similarity
from paperz.references.pairing import pair_references
from paperz.references.triage import plan_reconciliation


def _g(
    key: str,
    title: str | None,
    authors: list[str],
    year: int | None = None,
    doi: str | None = None,
    arxiv_id: str | None = None,
    url: str | None = None,
) -> ParsedReference:
    return ParsedReference(
        key=key,
        title=title,
        authors=authors,
        year=year,
        doi=doi,
        arxiv_id=arxiv_id,
        raw=title,
        venue=None,
        url=url,
        pmid=None,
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


T_FIFTH = (
    "The Fifth PASCAL Workshop on Recognizing and Understanding Human Actions "
    "in Unconstrained Environments and its Challenge"
)
T_SEVENTH = (
    "The Seventh PASCAL Workshop on Recognizing and Understanding Human Actions "
    "in Unconstrained Environments and its Challenge"
)
AUTHORS = ["M. Blank", "L. Wang"]


def test_ordinal_different_works_not_paired_as_same_work() -> None:
    """GROBID has the Fifth, S2 links (by DOI) the Seventh: different works, same authors.

    They must NOT pair with agree=True (that would attach the S2 link to the Fifth's edge).
    """
    assert title_similarity(canonical_title(T_FIFTH), canonical_title(T_SEVENTH)) >= 0.9
    grobid = [_g("b1", T_FIFTH, AUTHORS, 2010)]
    s2 = [_s(T_SEVENTH, AUTHORS, 2012, doi="10.1234/seventh")]
    pairs = pair_references(grobid, s2)
    assert pairs == [] or all(not p.agree for p in pairs), (
        f"fifth/seventh PASCAL paired as same work: {pairs}"
    )


def test_same_author_different_surveys_not_paired_as_same_work() -> None:
    """Two different papers by the same authors with similar (but < 0.9) titles must not be
    merged through the author-overlap tier with agree=True."""
    grobid = [
        _g(
            "b1",
            "Graph Neural Networks for Drug Discovery: A Comprehensive Survey of "
            "Methods and Benchmarks",
            AUTHORS,
            2021,
        )
    ]
    s2 = [
        _s(
            "Graph Neural Networks for Molecule Representation: A Survey of Methods and "
            "Applications",
            AUTHORS,
            2022,
            doi="10.1234/other",
        )
    ]
    pairs = pair_references(grobid, s2)
    assert pairs == [] or all(not p.agree for p in pairs), (
        f"same-author different papers paired as same work: {pairs}"
    )


def test_year_is_weak_evidence_on_exact_title() -> None:
    """GROBID read the arXiv id as the year (1909 for ALBERT): an exact-title pair with
    contradicting years still agrees (years are weak)."""
    grobid = [
        _g(
            "b1",
            "ALBERT: A Lite BERT for Self-supervised Learning",
            ["Z. Lan"],
            1909,
            arxiv_id="1909.11942",
        )
    ]
    s2 = [
        _s(
            "ALBERT: A Lite BERT for Self-supervised Learning of Language Representations",
            ["Z. Lan"],
            2019,
            s2="a" * 40,
        )
    ]
    pairs = pair_references(grobid, s2)
    assert len(pairs) == 1 and pairs[0].agree, f"expected an agreeing pair, got {pairs}"


def test_short_generic_title_pairs_as_mismatch() -> None:
    """An id-ful S2 entry with a short title that pairs with a GROBID entry is a *mismatch*
    (the LLM check decides), never a silent agree."""
    grobid = [_g("b1", "Cursor: the AI code editor", [], None, url="https://cursor.com")]
    s2 = [_s("Cursor", [], None, doi="10.9999/cursor2009")]
    pairs = pair_references(grobid, s2)
    assert len(pairs) == 1 and not pairs[0].agree, f"expected a mismatch pair, got {pairs}"
    plan = plan_reconciliation(grobid, s2)
    assert all(item.check is not None for item in plan.s2), (
        "the S2 entry must be routed to the check"
    )


def test_preprint_journal_same_work_pairs() -> None:
    """A preprint and its published version (different titles, same authors) pair as the same
    work - this is the intended fuzzy behaviour."""
    grobid = [
        _g(
            "b1",
            "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding",
            ["J. Devlin"],
            2018,
            arxiv_id="1810.04805",
        )
    ]
    s2 = [
        _s(
            "Bert: pre-training of deep bidirectional transformers for language understanding",
            ["J. Devlin", "M. Chang"],
            2019,
            doi="10.18653/v1/n19-1423",
        )
    ]
    pairs = pair_references(grobid, s2)
    assert len(pairs) == 1 and pairs[0].agree, f"expected an agreeing pair, got {pairs}"


def test_unpaired_short_title_goes_to_link_check() -> None:
    """An unpaired id-ful S2 entry with a short/generic title is routed to the LLM check
    instead of staying linked silently."""
    plan = plan_reconciliation([], [_s("Representation Learning", [], None, doi="10.9999/rl")])
    assert plan.s2[0].check is not None and not plan.s2[0].drop
    plan = plan_reconciliation(
        [],
        [
            _s(
                "The Twelfth International Conference on Learning Representations",
                [],
                None,
                doi="10.9999/iclr",
            )
        ],
    )
    assert plan.s2[0].check is not None and not plan.s2[0].drop
