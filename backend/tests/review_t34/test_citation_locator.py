"""Review finding (minor): a known citation key with a Pandoc locator is stripped whole.

Design §8 uses ``[@citation_key, p. N]``; a review page that cites ``[@k1, p. 3]`` for a known key
``k1`` currently loses the whole citation, because ``strip_unknown_citations`` splits the group on
``;`` only and compares the whole remainder (``"k1, p. 3"``) against the known keys. Keeping
``[@k1]`` would preserve the link; stripping it removes a valid citation (and is logged as an
"unknown key", which it is not).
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
