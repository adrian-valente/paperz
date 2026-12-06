"""The server-side ``display_title`` of a citation edge (R6, "Reference display" decision).

Every reference shows what the paper wrote: the S2/stub title when the edge is linked and the
cited paper has one; otherwise GROBID's title (``citations.raw_title``); otherwise a title
derived from the raw string; otherwise ``"authors (year)"``; otherwise the URL's host and
path. The frontend never shows "Unresolved reference" or "(untitled)" when anything is known —
this function is the single place that computes it.
"""

from urllib.parse import urlsplit

from paperz.models.papers import Citation
from paperz.pipeline.reference_resolution import extract_url, parse_raw_reference

__all__ = ["display_title"]


def _url_host_path(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = parts.hostname
    if not host:
        return None
    path = parts.path.rstrip("/")
    return f"{host}{path}" if path else host


def display_title(row: Citation, cited_title: str | None) -> str | None:
    """The display title of one citation edge (see the module docstring), or ``None`` when
    nothing at all is known about the reference. ``cited_title`` is the linked paper's title
    (the S2/stub title) when the edge is resolved."""
    if cited_title:
        return cited_title
    if row.raw_title:
        return row.raw_title
    raw = row.raw_reference or ""
    if raw:
        fields = parse_raw_reference(raw)
        if fields.title:
            return fields.title
    if row.raw_authors:
        if row.raw_year is not None:
            return f"{row.raw_authors} ({row.raw_year})"
        return row.raw_authors
    url = row.raw_url or (extract_url(raw) if raw else None)
    if url:
        return _url_host_path(url)
    return None
