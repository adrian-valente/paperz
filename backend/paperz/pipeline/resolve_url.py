"""Publisher-URL resolution (design §6.1, "Paste ... URL" → ``UnresolvedUrl``).

T4a's :func:`~paperz.pipeline.identifiers.parse_identifier` maps the known hosts directly;
any other URL lands here as :class:`~paperz.contracts.sources.UnresolvedUrl`. This module
fetches the page (bounded size and time, through the shared HTTP client factory from T3) and
reads the Highwire/Google-Scholar ``citation_*`` meta tags and ``dc.identifier``, then
normalizes the value with ``parse_identifier``.

Priority: ``citation_doi`` → ``citation_arxiv_id`` → ``citation_pmid`` → ``dc.identifier``.
Returns ``None`` when the page cannot be fetched, is not HTML, carries no usable tag, or is a
URL the server must not fetch (:func:`is_fetchable_url`) — the caller (T7's resolve step) then
keeps the URL as a landing-page artifact instead.

SSRF note: only a parsed :class:`Identifier` is ever returned, never page content, and
:func:`is_fetchable_url` rejects non-http(s) schemes, ``localhost`` and IP literals outside the
global range. **Residual risk (accepted):** a *hostname* that resolves to a private/loopback IP
(DNS rebinding or a hostile record) is not detected, because the check runs on the URL string
before any DNS lookup; when ``settings.http_mock_url`` is set (T12a mock sources), the mock
transport rewrites the request and the guard applies to the original pasted URL only.
"""

import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit

import httpx
from lxml import html as lxml_html

from paperz.contracts.sources import Identifier, UnresolvedUrl
from paperz.core.http import create_http_client
from paperz.core.settings import Settings
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier

__all__ = [
    "MAX_PAGE_BYTES",
    "PAGE_TIMEOUT",
    "extract_meta_identifier",
    "is_fetchable_url",
    "resolve_unresolved_url",
]

#: Upper bound on how many bytes of the page are read. Meta tags live in ``<head>``, so a
#: couple of hundred KB is plenty; large pages (some publisher pages inline megabytes of JSON)
#: are cut off instead of downloaded whole.
MAX_PAGE_BYTES = 2_000_000

#: Page fetches are bounded in time as well (resolve runs on the worker queue).
PAGE_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

#: Meta tag names read, in priority order. ``dc.identifier`` is checked last: it may hold a
#: DOI, a PMID, or a URL, and is normalized like any other pasted string.
_META_NAMES = ("citation_doi", "citation_arxiv_id", "citation_pmid", "dc.identifier")

_HTML_CONTENT_HINTS = ("html", "xml")


def _host_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The IP literal a URL host denotes, or ``None`` for a real hostname.

    Besides plain forms, ``socket.inet_aton`` accepts the shorthand notations browsers and
    resolvers also accept (``127.1``, ``2130706433``, ``0x7f.1``), so they are classified as IPs
    too, not treated as hostnames.
    """
    host = host.split("%", 1)[0]  # drop an IPv6 zone id (fe80::1%eth0)
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def is_fetchable_url(url: str) -> bool:
    """Whether the server may fetch ``url`` at all (SSRF guard for the resolve step).

    Rejects non-http(s) schemes, empty hosts, ``localhost`` (any depth), and IP literals that
    are not globally routable (loopback, private, link-local, unspecified, reserved, multicast
    — e.g. ``127.0.0.1``, ``10.0.0.5``, ``169.254.169.254``, ``[::1]``). Hostnames are checked
    as strings; a public hostname resolving to a private IP is the documented residual risk.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return False
    ip = _host_ip_literal(host)
    if ip is not None:
        return ip.is_global
    return True  # a hostname, not an IP literal: DNS-based risk is documented above


def extract_meta_identifier(page: bytes | str) -> Identifier | None:
    """Parse the ``citation_*`` / ``dc.identifier`` meta tags of an HTML page (pure function).

    Each candidate value is normalized with
    :func:`~paperz.pipeline.identifiers.parse_identifier`; the first value that parses to an
    :class:`Identifier` wins. Values that parse to another ``UnresolvedUrl`` or raise
    :class:`InvalidIdentifier` are skipped.
    """
    if not page:
        return None
    try:
        document = lxml_html.fromstring(page)
    except (ValueError, lxml_html.ParserError):
        return None
    if document is None:
        return None
    # translate() makes the @name comparison case-insensitive (some pages emit CITATION_DOI).
    for name in _META_NAMES:
        xpath = (
            "//meta[translate(@name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ',"
            "'abcdefghijklmnopqrstuvwxyz')=$name]/@content"
        )
        results: Any = document.xpath(xpath, name=name)
        for value in results:
            if not isinstance(value, str):
                continue
            try:
                parsed = parse_identifier(value)
            except InvalidIdentifier:
                continue
            if isinstance(parsed, Identifier):
                return parsed
    return None


async def _fetch_page_bounded(client: httpx.AsyncClient, url: str) -> bytes | None:
    """GET ``url``, reading at most :data:`MAX_PAGE_BYTES` bytes. ``None`` on any failure or
    non-HTML content type (e.g. the URL points straight at a PDF)."""
    try:
        async with client.stream("GET", url) as response:
            if response.status_code != 200:
                return None
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type and not any(hint in content_type for hint in _HTML_CONTENT_HINTS):
                return None
            chunks: list[bytes] = []
            remaining = MAX_PAGE_BYTES
            async for chunk in response.aiter_bytes(65536):
                if remaining <= 0:
                    break
                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)
    except httpx.HTTPError:
        return None


async def resolve_unresolved_url(
    target: UnresolvedUrl,
    *,
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> Identifier | None:
    """Resolve a publisher landing page to an :class:`Identifier` via its meta tags.

    Uses :func:`paperz.core.http.create_http_client` (shared User-Agent, redirects followed)
    with :data:`PAGE_TIMEOUT`, unless the caller passes its own ``client`` (tests). Returns
    ``None`` when the page has no usable identifier meta tag, cannot be fetched, or the URL is
    rejected by :func:`is_fetchable_url`.

    The fetchability check applies to the original ``target.url``; when
    ``settings.http_mock_url`` is set, the mock transport rewrites the request afterwards, so
    mocked publisher URLs keep working.
    """
    if not is_fetchable_url(target.url):
        return None
    own_client = client is None
    http = client if client is not None else create_http_client(settings, timeout=PAGE_TIMEOUT)
    try:
        page = await _fetch_page_bounded(http, target.url)
    finally:
        if own_client:
            await http.aclose()
    if page is None:
        return None
    return extract_meta_identifier(page)
