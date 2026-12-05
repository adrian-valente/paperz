"""Citation-key discipline for review pages (design §6.8; planning sprint 3 T34).

Review pages cite papers as ``[@citation_key]``; groups like ``[@a; @b]`` cite several papers at
once. The LLM may only cite keys it was given (the prompt inputs validate that at construction —
see :mod:`paperz.llm.defaults.reviews`), but it can still invent keys, so **after every LLM
result** the engine keeps only the citations whose key belongs to a paper in the library and
strips the rest, logging and counting what was stripped.

When a placeholder citation key is renamed (R7), :func:`rename_citation_key` rewrites
``[@old]`` → ``[@new]`` in the page's Markdown, keeping groups and Pandoc locators intact.
"""

import logging
import re

__all__ = [
    "CITATION_RE",
    "extract_citation_keys",
    "rename_citation_key",
    "strip_unknown_citations",
]

logger = logging.getLogger("paperz.reviews.citations")

#: One citation group: ``[@key]``, ``[@a; @b]`` (Pandoc-style, semicolon-separated) or with a
#: locator, ``[@key, p. 3]`` (design §8).
CITATION_RE = re.compile(r"\[@([^\[\]]+)\]")


def _key_of(raw: str) -> str:
    """The citation key of one group element: the part before the first comma (a Pandoc locator
    like ``, p. 3`` is not part of the key), without the leading ``@``."""
    return raw.split(",", 1)[0].strip().lstrip("@")


def extract_citation_keys(content_md: str) -> list[str]:
    """Every citation key mentioned in ``content_md`` (groups split, locators stripped), in
    order of appearance, duplicates kept."""
    keys: list[str] = []
    for match in CITATION_RE.finditer(content_md):
        keys.extend(_key_of(k) for k in match.group(1).split(";") if k.strip())
    return keys


def strip_unknown_citations(content_md: str, known_keys: set[str]) -> tuple[str, int, list[str]]:
    """Remove every citation whose key is not in ``known_keys`` (the citation keys of the
    papers in the library).

    Returns ``(cleaned_md, stripped_count, stripped_keys)``: ``stripped_count`` counts the
    stripped *keys* (a group ``[@a; @nope]`` with ``a`` known keeps ``[@a]`` and strips one key;
    a group with no known key is removed entirely). A key with a Pandoc locator
    (``[@k1, p. 3]``) matches on its key ``k1`` and is kept as ``[@k1]``. The caller logs the
    result.
    """
    stripped: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        keys = [_key_of(k) for k in match.group(1).split(";") if k.strip()]
        kept = [k for k in keys if k in known_keys]
        for key in keys:
            if key not in known_keys:
                stripped.append(key)
        if not kept:
            return ""
        # locators are dropped on keep: the emitted form is the bare [@key]
        return "[@" + "; @".join(kept) + "]"

    cleaned = CITATION_RE.sub(_replace, content_md)
    return cleaned, len(stripped), sorted(set(stripped))


def _rename_element(element: str, old_key: str, new_key: str) -> str:
    """One group element with its key token replaced (any Pandoc locator is kept as is).

    The first element of a group loses its ``@`` to the ``\\[@`` of :data:`CITATION_RE`, so the
    ``@`` is restored here.
    """
    stripped = element.strip()
    if not stripped.startswith("@"):
        stripped = f"@{stripped}"
    rest = stripped[len(old_key) + 1 :]
    return f"@{new_key}{rest}"


def rename_citation_key(content_md: str, old_key: str, new_key: str | None) -> str:
    """Rewrite every citation of ``old_key`` in ``content_md`` to ``new_key``.

    Groups (``[@old; @other]``) and locators (``[@old, p. 3]``) are preserved; other keys are
    left untouched. When ``new_key`` is ``None`` the citation is removed instead (a paper without
    a key cannot be cited), and a group left with no keys is removed entirely. Returns the
    content unchanged when it does not cite ``old_key``.
    """

    def _replace(match: re.Match[str]) -> str:
        elements = [e for e in match.group(1).split(";") if e.strip()]
        if not any(_key_of(e) == old_key for e in elements):
            return match.group(0)  # nothing renamed: keep the original text verbatim
        kept: list[str] = []
        for element in elements:
            stripped = element.strip()
            if not stripped.startswith("@"):
                stripped = f"@{stripped}"
            if _key_of(element) != old_key:
                kept.append(stripped)
            elif new_key is not None:
                kept.append(_rename_element(element, old_key, new_key))
        if not kept:
            return ""
        return "[" + "; ".join(kept) + "]"

    return CITATION_RE.sub(_replace, content_md)
