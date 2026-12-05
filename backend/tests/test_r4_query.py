"""R4 unit tests: :func:`paperz.library.query.parse_search_terms` — the free-form ``q``
tokenizer of ``GET /papers`` (quoted phrases, the term cap, punctuation trimming)."""

import pytest

from paperz.library.query import MAX_TERMS, parse_search_terms


@pytest.mark.parametrize(
    ("q", "expected"),
    [
        ("", []),
        ("   ", []),
        ("vaswani", ["vaswani"]),
        ("  vaswani   2017 ", ["vaswani", "2017"]),
        ('"bitter lesson"', ["bitter lesson"]),
        ('"bitter lesson" sutton, 2019!', ["bitter lesson", "sutton", "2019"]),
        ('attention "all you need"', ["attention", "all you need"]),
        ("(vaswani)", ["vaswani"]),
        ("…2017…", ["2017"]),
        ('""', []),
        ('"unclosed quote', ["unclosed quote"]),
        ("50%_off\\special", ["50%_off\\special"]),
        ("c++", ["c++"]),
        ("c#", ["c#"]),
        ("a_b", ["a_b"]),
    ],
)
def test_parse_search_terms(q: str, expected: list[str]) -> None:
    assert parse_search_terms(q) == expected


def test_at_most_max_terms_are_kept() -> None:
    q = " ".join(f"term{i}" for i in range(20))
    terms = parse_search_terms(q)
    assert terms == [f"term{i}" for i in range(MAX_TERMS)]
    assert len(terms) == 8


def test_punctuation_only_terms_are_dropped() -> None:
    assert parse_search_terms('"…" , ; ! ( )') == []
    assert parse_search_terms("vaswani ... 2017") == ["vaswani", "2017"]
