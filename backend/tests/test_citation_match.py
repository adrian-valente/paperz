"""Unit tests for the citation-key matcher (``paperz.references.citation_match``): the
normalizations, the venue-compatibility rule, the strict/relaxed acceptance rules and the
rank-order acceptance — including the edge cases the live investigation measured
(``_orchestration/inv/refs-probe/NOTES.json``): a reprint of an old book with the *highest* score
is rejected on the year, an OCR typo (Engel/Engle) is rejected, and "Brain Res" written for an
"Exp Brain Res" record passes the rule as written (ordered prefix match). Pure functions — no
database, no network.
"""

import pytest

from paperz.references.citation_match import (
    CitationCandidate,
    CitationKey,
    accept,
    build_bibliographic_query,
    citation_key,
    first_page_of,
    normalize_number,
    normalize_surname,
    relaxed_match,
    strict_match,
    surname_of,
    venue_compatible,
    venue_tokens,
)

# --- normalizations ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "name,expected",
    [
        ("Hubel", "hubel"),
        ("O'Brien", "obrien"),
        ("Smith-Jones", "smithjones"),
        ("Müller", "muller"),
        ("Émile", "emile"),
        ("", ""),
    ],
)
def test_normalize_surname(name: str, expected: str) -> None:
    assert normalize_surname(name) == expected


@pytest.mark.parametrize(
    "name,expected",
    [
        ("D. H. Hubel", "hubel"),
        ("Hubel DH", "dh"),  # PubMed names are handled by the client (first token), not here
        ("Émile Zola", "zola"),
        ("van der Berg", "berg"),
    ],
)
def test_surname_of_takes_last_token(name: str, expected: str) -> None:
    assert surname_of(name) == expected


@pytest.mark.parametrize(
    "value,expected",
    [
        ("160", "160"),
        ("041", "41"),
        ("41-41", "41"),  # Crossref's volume range: the first number
        ("106\u2013154", "106"),  # en dash
        ("106\u2014154", "106"),  # em dash
        ("e1001", "1001"),  # the numeric part of an article number
        ("S12", "12"),
        ("XII", ""),  # no digits at all
        (None, ""),
        ("", ""),
    ],
)
def test_first_page_of(value: str | None, expected: str) -> None:
    assert first_page_of(value) == expected


def test_normalize_number() -> None:
    assert normalize_number("160") == "160"
    assert normalize_number("041") == "41"
    assert normalize_number("e1001") == "1001"
    assert normalize_number("XII") == ""
    assert normalize_number(None) == ""


# --- venue tokens and compatibility ---------------------------------------------------------


def test_venue_tokens_strips_parentheticals_punctuation_stopwords() -> None:
    assert venue_tokens("J. Physiol. (London)") == ["physiol"]
    assert venue_tokens("Journal of Physiology") == ["journal", "physiology"]
    assert venue_tokens("Proc Natl Acad Sci USA") == ["proc", "natl", "acad", "sci", "usa"]
    assert venue_tokens(" Bull.  de la Société ... ") == ["bull", "societe"]
    assert venue_tokens("Nature & Science") == ["nature", "science"]  # "&" yields no token
    assert venue_tokens("") == []
    assert venue_tokens(None) == []


@pytest.mark.parametrize(
    "written,containers,expected",
    [
        # abbreviation tokens are in-order prefixes of the full name's tokens
        ("J Physiol", ["Journal of Physiology"], True),
        ("Exp Brain Res", ["Experimental Brain Research"], True),
        ("Phys Rev E", ["Physical Review E"], True),
        # equality with a short title / ISO abbreviation
        ("J Physiol", ["Journal of Physiology", "J Physiol"], True),
        ("Phys Rev E", ["Phys. Rev. E"], True),
        # "Brain Res" written for an "Exp Brain Res" record: the rule as written accepts it
        # (ordered prefix match: brain~brain, res~research) — documented decision, see
        # test_brain_res_matches_exp_brain_res_by_the_rule_as_written below
        ("Brain Res", ["Experimental Brain Research"], True),
        # a missing candidate venue is not compatible
        ("J Physiol", [], False),
        ("J Physiol", [""], False),
        # a different journal is not compatible
        ("J Neurosci", ["Journal of Physiology"], False),
        ("J Physiol", ["Journal of Neuroscience"], False),
        # a missing written venue is not compatible either
        (None, ["Journal of Physiology"], False),
        ("", ["Journal of Physiology"], False),
    ],
)
def test_venue_compatible(written: str | None, containers: list[str], expected: bool) -> None:
    assert venue_compatible(written, containers) is expected


def test_brain_res_matches_exp_brain_res_by_the_rule_as_written() -> None:
    """The rule as written — "the written venue's tokens are, in order, prefixes of the
    candidate's full-name tokens" — accepts "Brain Res" against "Experimental Brain Research"
    (brain~brain, res~research), so a record with matching volume and page links. That is the
    documented decision: the investigation's b12 (Tolhurst 1981, "Brain Res", v41, p414) was
    linked exactly this way (its real venue is Exp Brain Res)."""
    assert venue_compatible("Brain Res", ["Experimental Brain Research"]) is True


# --- the citation key ----------------------------------------------------------------


def test_citation_key_needs_surname_year_venue_and_volume_or_page() -> None:
    assert (
        citation_key(
            first_author="D. H. Hubel",
            authors=["D. H. Hubel", "T. N. Wiesel"],
            year=1962,
            venue="J. Physiol.",
            volume="160",
            first_page="106",
        )
        is not None
    )
    key = citation_key(
        first_author="K A C Martin",
        authors=["K A C Martin"],
        year=1988,
        venue="Q. J. Exp. Physiol.",
        volume="73",
        first_page="637",
    )
    assert key is not None
    assert key.first_surname == "martin"
    assert key.surnames == ("martin",)
    assert key.year == 1988
    # volume only, or first page only, is enough
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue="J Physiol",
            volume="160",
            first_page=None,
        )
        is not None
    )
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue="J Physiol",
            volume=None,
            first_page="106",
        )
        is not None
    )
    # missing surname / year / venue / both volume and page -> no usable key
    assert (
        citation_key(
            first_author=None,
            authors=[],
            year=1962,
            venue="J Physiol",
            volume="160",
            first_page="106",
        )
        is None
    )
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=None,
            venue="J Physiol",
            volume="160",
            first_page="106",
        )
        is None
    )
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue=None,
            volume="160",
            first_page="106",
        )
        is None
    )
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue="J Physiol",
            volume=None,
            first_page=None,
        )
        is None
    )
    # a volume whose numeric part is empty and no page: no key ("XII" carries no digit)
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue="J Physiol",
            volume="XII",
            first_page=None,
        )
        is None
    )
    # "e1001" / "S12" are kept as text at parse time but their numeric part still makes a key
    assert (
        citation_key(
            first_author="Hubel",
            authors=["Hubel"],
            year=1962,
            venue="J Physiol",
            volume=None,
            first_page="e1001",
        )
        is not None
    )


# --- the acceptance rules ---------------------------------------------------------------


def _key(**kwargs: object) -> CitationKey:
    defaults: dict[str, object] = dict(
        first_author="D. H. Hubel",
        authors=["D. H. Hubel", "T. N. Wiesel"],
        year=1962,
        venue="J. Physiol.",
        volume="160",
        first_page="106",
    )
    defaults.update(kwargs)
    key = citation_key(**defaults)  # type: ignore[arg-type]
    assert key is not None
    return key


def _cand(**kwargs: object) -> CitationCandidate:
    defaults = dict(
        source="crossref",
        doi="10.1113/jphysiol.1962.sp006837",
        title="Receptive fields of single neurones in the cat's striate cortex",
        year=1962,
        surnames=("hubel", "wiesel"),
        volume="160",
        first_page="106",
        containers=("Journal of Physiology", "J Physiol"),
        score=42.0,
    )
    defaults.update(kwargs)
    return CitationCandidate(**defaults)


def test_strict_match_accepts_the_hubel_wiesel_record() -> None:
    key = _key()
    assert strict_match(key, _cand()) is True


def test_strict_match_year_tolerance_is_one() -> None:
    key = _key()
    assert strict_match(key, _cand(year=1963)) is True
    assert strict_match(key, _cand(year=1961)) is True
    assert strict_match(key, _cand(year=1964)) is False
    assert strict_match(key, _cand(year=None)) is False


def test_strict_match_volume_or_first_page() -> None:
    key = _key()
    # volume equal, page different -> ok (OR)
    assert strict_match(key, _cand(volume="160", first_page="999")) is True
    # page equal (first number of the range), volume different -> ok
    assert strict_match(key, _cand(volume="999", first_page="106-154")) is True
    # Crossref's "41-41" volume compares by its first number
    assert strict_match(key, _cand(volume="160-160", first_page="999")) is True
    # neither equal -> no
    assert strict_match(key, _cand(volume="161", first_page="107")) is False
    # leading zeros are stripped
    assert strict_match(key, _cand(volume="0160", first_page="999")) is True


def test_strict_match_surname_must_be_equal() -> None:
    key = _key()
    assert strict_match(key, _cand(surnames=("wiesel",))) is False
    # Engel/Engle, an OCR typo in the written surname: rejected (a false negative is fine)
    engle_key = _key(first_author="Engle", authors=["Engle"])
    assert strict_match(engle_key, _cand(surnames=("engel",))) is False


def test_strict_match_venue_must_be_compatible() -> None:
    key = _key()
    assert strict_match(key, _cand(containers=("Journal of Neuroscience",))) is False
    assert strict_match(key, _cand(containers=())) is False


def test_relaxed_match_for_author_order_errors() -> None:
    # GROBID wrote the authors in the wrong order: the candidate's first author is the
    # written SECOND author — volume AND first page both equal -> accepted
    key = _key(authors=["T. N. Wiesel", "D. H. Hubel"], first_author="T. N. Wiesel")
    assert strict_match(key, _cand()) is False  # first-author surname differs
    assert relaxed_match(key, _cand(surnames=("hubel", "wiesel"))) is True
    # relaxed needs volume AND page both equal
    assert relaxed_match(key, _cand(surnames=("hubel",), volume="161", first_page="106")) is False
    assert relaxed_match(key, _cand(surnames=("hubel",), volume="160", first_page="107")) is False
    # ... and the year within ±1 and a compatible venue
    assert relaxed_match(key, _cand(surnames=("hubel",), year=1964)) is False
    assert relaxed_match(key, _cand(surnames=("hubel",), containers=("J Neurosci",))) is False
    # the candidate's first author must be one of the WRITTEN authors (any of them)
    assert relaxed_match(key, _cand(surnames=("sompolinsky",))) is False


def test_accept_takes_the_first_candidate_in_rank_order_that_passes() -> None:
    key = _key()
    wrong = _cand(doi="10.9999/wrong", surnames=("other",), score=135.2)
    right = _cand(doi="10.1113/right")
    assert accept(key, [wrong, right]) is right
    assert accept(key, [wrong]) is None
    assert accept(key, []) is None


def test_score_is_never_enough_the_reprint_case() -> None:
    """NOTES.json: a 2018 reprint of a 1975 book had the *highest* Crossref score (135.2) and was
    the one wrong top-1 — the year rule rejects it, whatever the score."""
    key = _key(
        first_author="Forster",
        authors=["Forster"],
        year=1975,
        venue="Some Old Book Publisher",
        volume=None,
        first_page="1",
    )
    reprint = _cand(
        doi="10.9999/reprint-2018",
        title="The same old book (reprint)",
        year=2018,
        surnames=("forster",),
        volume=None,
        first_page="1",
        containers=("Some Old Book Publisher",),
        score=135.2,
    )
    assert strict_match(key, reprint) is False  # |1975-2018| > 1
    assert relaxed_match(key, reprint) is False
    assert accept(key, [reprint]) is None


def test_build_bibliographic_query() -> None:
    query = build_bibliographic_query(
        authors=["D. H. Hubel", "T. N. Wiesel"],
        year=1962,
        title=None,
        venue="J. Physiol.",
        volume="160",
        first_page="106",
        last_page="154",
    )
    assert query == "D. H. Hubel, T. N. Wiesel (1962) J. Physiol. 160, 106\u2013154"
    # with a title
    assert (
        build_bibliographic_query(
            authors=["A. Author"],
            year=2020,
            title="A title",
            venue="Nature",
            volume="1",
            first_page="2",
            last_page=None,
        )
        == "A. Author (2020) A title Nature 1, 2"
    )
    # volume only
    assert (
        build_bibliographic_query(
            authors=[],
            year=None,
            title=None,
            venue="Nature",
            volume="585",
            first_page=None,
            last_page=None,
        )
        == "Nature 585"
    )
