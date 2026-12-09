"""Citations with a Pandoc locator (design §8: ``[@citation_key, p. N]``).

``strip_unknown_citations`` matches a group element on its key alone: ``[@k1, p. 3]`` with a known
``k1`` is kept (as ``[@k1]``) and not counted as an unknown key; an unknown key with a locator is
stripped.
"""

from paperz.reviews.citations import strip_unknown_citations


def test_known_key_with_page_locator_is_kept() -> None:
    cleaned, count, keys = strip_unknown_citations("See [@k1, p. 3] and [@k1].", {"k1"})
    assert cleaned == "See [@k1] and [@k1]."
    assert count == 0 and keys == []


def test_unknown_key_with_locator_is_stripped() -> None:
    cleaned, count, keys = strip_unknown_citations("See [@nope, p. 3].", {"k1"})
    assert cleaned == "See ."
    assert count == 1 and keys == ["nope"]
