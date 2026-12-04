"""Snippet rendering for search results (design §7; planning/2026-12-04-sprint-4.md T44).

Snippets are returned as ``[{text, match}]`` segments, **never HTML** — the frontend renders
``match`` pieces with ``<mark>`` itself. For a full-text hit the snippet is
``ts_headline('english', text, tsquery)`` with unique start/stop markers that cannot occur in
real text (private-use area characters), split into segments on those markers. For a vector-only
hit (no lexical match) the snippet is the passage start — the first ~240 characters at a word
boundary — with no ``match`` segments.

Nothing is escaped (the UI renders text nodes); control characters are stripped from the segment
texts instead.
"""

import re

from paperz.schemas.search import SnippetSegment

__all__ = [
    "HEADLINE_OPTIONS",
    "prefix_segments",
    "segments_from_headline",
    "strip_control",
]

#: ``ts_headline`` start/stop markers: private-use area characters, which do not occur in indexed
#: text (the vectors only see real words), so they survive the headline and are split on.
MARK_START = "\ue000"
MARK_STOP = "\ue001"

#: ``ts_headline`` options: a bounded window around the matches, with our markers as delimiters.
HEADLINE_OPTIONS = f"MaxWords=40, MinWords=12, StartSel={MARK_START}, StopSel={MARK_STOP}"

#: Characters stripped from snippet texts: C0/C1 control characters and the two markers.
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\ue000\ue001]")

#: Characters of a vector-only snippet (the passage start).
PREFIX_SNIPPET_CHARS = 240


def strip_control(text: str) -> str:
    """``text`` without control characters (and the headline markers)."""
    return _CONTROL_RE.sub("", text)


def segments_from_headline(headline: str) -> list[SnippetSegment]:
    """Split a ``ts_headline`` output (with :data:`MARK_START`/:data:`MARK_STOP` delimiters) into
    ``[{text, match}]`` segments. Empty segments (e.g. when the headline starts with a match) are
    dropped; segment texts are stripped of control characters."""
    segments: list[SnippetSegment] = []
    buffer = ""
    match = False
    i = 0
    while i < len(headline):
        if headline.startswith(MARK_START, i):
            if buffer:
                segments.append(SnippetSegment(text=strip_control(buffer), match=match))
                buffer = ""
            match = True
            i += 1
        elif headline.startswith(MARK_STOP, i):
            if buffer:
                segments.append(SnippetSegment(text=strip_control(buffer), match=match))
                buffer = ""
            match = False
            i += 1
        else:
            buffer += headline[i]
            i += 1
    if buffer:
        segments.append(SnippetSegment(text=strip_control(buffer), match=match))
    return [segment for segment in segments if segment.text]


def prefix_segments(text: str, max_chars: int = PREFIX_SNIPPET_CHARS) -> list[SnippetSegment]:
    """The snippet of a vector-only hit: the first ``max_chars`` characters of the passage, cut at
    a word boundary, as a single non-matching segment (with an ellipsis when truncated)."""
    cleaned = strip_control(text)
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [SnippetSegment(text=cleaned, match=False)]
    cut = cleaned[:max_chars]
    space = cut.rfind(" ")
    if space > 0:
        cut = cut[:space]
    return [SnippetSegment(text=f"{cut} …", match=False)]
