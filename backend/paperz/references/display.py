"""The server-side ``display_title`` of a citation edge.

Every reference shows what the paper wrote: the S2/stub title when the edge is linked and the
cited paper has one; otherwise GROBID's title (``citations.raw_title``); otherwise a title
derived from the raw string; otherwise the reference **as written** — authors (year), venue,
volume and pages, e.g. ``"D. H. Hubel, T. N. Wiesel (1962). J. Physiol. 160, 106-154"`` for a
title-less raw edge; otherwise the URL's host and path. The frontend never shows "Unresolved
reference" or "(untitled)" when anything is known — this function is the single place that
computes it.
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


def _as_written(row: Citation) -> str | None:
    """A title-less raw edge as the paper wrote it: ``Authors (Year). Venue volume, first-last``
    (en dash built with chr() so the source stays ASCII), each part only when known."""
    head = " ".join(
        part
        for part in (
            row.raw_authors,
            f"({row.raw_year})" if row.raw_year is not None else None,
        )
        if part
    )
    volume = (row.raw_volume or "").strip()
    first = (row.raw_first_page or "").strip()
    last = (row.raw_last_page or "").strip()
    pages = first
    if first and last and last != first:
        pages = f"{first}{chr(0x2013)}{last}"
    elif last and not first:
        pages = last
    details = volume
    if pages:
        details = f"{volume}, {pages}" if volume else pages
    venue = (row.raw_venue or "").strip()
    tail = f"{venue} {details}".strip() if details else venue
    if head and tail:
        return f"{head}. {tail}"
    return head or tail or None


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
        as_written = _as_written(row)
        if as_written:
            return as_written
        if row.raw_year is not None:
            return f"{row.raw_authors} ({row.raw_year})"
        return row.raw_authors
    url = row.raw_url or (extract_url(raw) if raw else None)
    if url:
        return _url_host_path(url)
    return None
