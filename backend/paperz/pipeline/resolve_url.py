"""Publisher-URL resolution (design §6.1, "Paste ... URL" → ``UnresolvedUrl``).

T4a's :func:`~paperz.pipeline.identifiers.parse_identifier` maps the known hosts directly;
any other URL lands here as :class:`~paperz.contracts.sources.UnresolvedUrl`. This module
fetches the page (fragment stripped, bounded size and time, through the shared HTTP client
factory from T3) and reads the Highwire/Google-Scholar ``citation_*`` meta tags and
``dc.identifier``, then normalizes the value with ``parse_identifier``.

Priority: ``citation_doi`` → ``citation_arxiv_id`` → ``citation_pmid`` → ``dc.identifier``.

**Blocked landing pages (F1).** Some publishers refuse automated access (401/403/429 or a
bot-challenge interstitial; the live run hit a 403 from ``www.cureus.com``). When the fetch is
refused **or** yields no identifier, :func:`resolve_landing_page` falls back to a Crossref
bibliographic search (``GET /works?query.bibliographic=...&rows=5``, through the existing
Crossref client and HTTP layer — rate limit, cache and polite ``mailto`` included) using the
title words of the URL slug (:func:`slug_title_phrase`). A candidate is accepted only on a
confident match (:func:`match_title_candidate`: **both** the slug-side token coverage
``|A∩B|/|slug tokens|`` and the token-set ratio ``|A∩B|/min(|A|,|B|)`` must be ≥
:data:`TITLE_MATCH_MIN_RATIO`, DOI required — this rejects short generic titles that are a mere
subset of the slug while still matching publisher-truncated slugs; a candidate on the same
registrable host as the pasted page is preferred but never required), and resolution then
continues with the found DOI. The caller (:func:`~paperz.pipeline.steps.resolve.ResolveStep`)
turns a refused-and-unmatched page into a permanent, user-facing failure — retrying a 403
cannot help.

SSRF note: only a parsed :class:`Identifier` is ever returned, never page content, and
:func:`is_fetchable_url` rejects non-http(s) schemes, ``localhost`` and IP literals outside the
global range. **Residual risk (accepted):** a *hostname* that resolves to a private/loopback IP
(DNS rebinding or a hostile record) is not detected, because the check runs on the URL string
before any DNS lookup; when ``settings.http_mock_url`` is set (T12a mock sources), the mock
transport rewrites the request and the guard applies to the original pasted URL only.

**Outages vs. refusals (T26).** A landing-page *outage* — the fetch fails at the transport level
(timeout, connection error) or answers 5xx — raises :class:`SourceUnavailable` from
:func:`resolve_landing_page`, so the resolve step's runner **defers** the queue item (design
§6.7) instead of failing the paper after its retries. A *refusal* (401/403/429 or a
bot-challenge page) is different: retrying cannot help, so it keeps F1's behaviour (the Crossref
title fallback, then a permanent failure when nothing matches). A ``SourceUnavailable`` raised by
the fallback searcher itself (its circuit breaker open) propagates the same way.
"""

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

import httpx
from lxml import html as lxml_html

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    Identifier,
    IdKind,
    SourcePaper,
    SourceUnavailable,
    UnresolvedUrl,
)
from paperz.core.http import create_http_client
from paperz.core.settings import Settings
from paperz.pipeline.identifiers import InvalidIdentifier, parse_identifier

__all__ = [
    "MAX_PAGE_BYTES",
    "OUTAGE_RETRY_AFTER_S",
    "PAGE_TIMEOUT",
    "SEARCH_ROWS",
    "TITLE_MATCH_MIN_RATIO",
    "BibliographicSearcher",
    "LandingPageResolution",
    "extract_meta_identifier",
    "is_fetchable_url",
    "match_title_candidate",
    "resolve_landing_page",
    "resolve_unresolved_url",
    "slug_title_phrase",
    "token_set_ratio",
]

#: How long the runner waits before retrying a landing-page outage (design §6.7 defer).
OUTAGE_RETRY_AFTER_S = 300.0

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

# --- blocked-landing-page fallback (F1) -------------------------------------------

#: How many Crossref works a bibliographic title search returns (``rows=5``).
SEARCH_ROWS = 5

#: HTTP statuses that mean the site refused the automated fetch (bot protection).
_REFUSED_STATUSES = frozenset({401, 403, 429})

#: Substrings that mark a typical bot-challenge / interstitial page (matched lowercased against
#: the first part of the body). Heuristic on purpose: a false positive only changes the error
#: wording, never what is fetched.
_BOT_CHALLENGE_MARKERS = (
    "cf-chl-",
    "cloudflare",
    "captcha",
    "challenge-platform",
    "just a moment",
    "verify you are human",
    "are you a robot",
    "enable javascript and cookies",
    "access denied",
    "bot detection",
    "datadome",
    "perimeterx",
)

#: A slug must carry at least this many words to be worth a bibliographic search.
SLUG_MIN_WORDS = 3

#: Leading numeric article id of a slug segment, e.g. ``32620-humidifier-use-...`` → ``32620-``.
_SLUG_ID_PREFIX = re.compile(r"^\d+(?:[-_.]\d+)*[-_.]")

#: Minimum :func:`token_set_ratio` for a confident title match.
TITLE_MATCH_MIN_RATIO = 0.9

#: Tokens dropped when comparing a URL slug against a candidate title: both sides derive from
#: the same title, so articles/conjunctions/prepositions carry no signal.
_TITLE_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "nor",
        "of",
        "in",
        "on",
        "at",
        "as",
        "by",
        "for",
        "with",
        "to",
        "from",
        "into",
        "onto",
        "via",
        "due",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "that",
        "this",
        "these",
        "those",
        "it",
        "its",
    }
)


class BibliographicSearcher(Protocol):
    """A source that can search works by a free-text bibliographic query (Crossref)."""

    async def search_bibliographic(
        self, query: str, *, rows: int = SEARCH_ROWS
    ) -> list[SourcePaper]: ...


@dataclass(frozen=True)
class LandingPageResolution:
    """The outcome of :func:`resolve_landing_page` for one landing page."""

    url: str
    """The URL actually fetched (the fragment stripped)."""
    host: str
    """The pasted page's hostname, lowercased."""
    identifier: Identifier | None
    """The resolved identifier (meta tag, or the confident Crossref title match), if any."""
    fetch_status: int | None
    """HTTP status of the page fetch; ``None`` on a transport error."""
    refused: bool
    """The site refused automated access: a 401/403/429 status, or a bot-challenge page."""


def _looks_like_bot_challenge(page: bytes) -> bool:
    """Whether ``page`` looks like a bot-challenge interstitial rather than a real article page."""
    lowered = page[:200_000].decode("utf-8", errors="ignore").lower()
    return any(marker in lowered for marker in _BOT_CHALLENGE_MARKERS)


def slug_title_phrase(url: str) -> str | None:
    """The title words a publisher URL slug carries, for the Crossref bibliographic fallback.

    ``https://www.cureus.com/articles/32620-humidifier-use-and-...-sputum#!/`` becomes
    ``"humidifier use and prone positioning ... sputum"``: the fragment and query are dropped
    (only the path is used), the last path segment is taken, a leading numeric article id
    (``32620-``) and a trailing ``.html``/``.htm``/``.pdf`` extension are stripped, and
    hyphens/underscores become spaces. Returns ``None`` when fewer than
    :data:`SLUG_MIN_WORDS` words remain.
    """
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    segment = path.rstrip("/").rsplit("/", 1)[-1]
    segment = re.sub(r"\.(html?|pdf)$", "", segment, flags=re.IGNORECASE)
    segment = _SLUG_ID_PREFIX.sub("", segment, count=1)
    words = [word for word in (part.strip() for part in re.split(r"[-_]+", segment)) if word]
    if len(words) < SLUG_MIN_WORDS:
        return None
    return " ".join(words)


def _title_tokens(text: str) -> frozenset[str]:
    """The normalized content tokens of a title: lowercased alphanumeric runs, stopwords dropped."""
    lowered = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return frozenset(word for word in lowered.split() if word not in _TITLE_STOPWORDS)


def token_set_ratio(a: frozenset[str], b: frozenset[str]) -> float:
    """Token-set similarity: the share of the *smaller* token set covered by the other
    (``|A ∩ B| / min(|A|, |B|)``). 1.0 when one side's tokens are a subset of the other's — the
    case for a URL slug derived from the article title — so subset matches score high (unlike
    Jaccard, which would punish the longer title)."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _registrable(host: str | None) -> str | None:
    """The last two labels of a hostname (``www.cureus.com`` → ``cureus.com``); ``None`` if absent.

    Deliberately naive — this is only the host-consistency *bonus* when ranking Crossref
    candidates, not a security check.
    """
    if not host:
        return None
    labels = host.lower().removeprefix("www.").split(".")
    if len(labels) < 2:
        return labels[0] if labels else None
    return ".".join(labels[-2:])


def _host_consistent(landing_host: str, candidate_url: str | None) -> bool:
    """Whether the candidate's landing URL sits on the same registrable domain as the pasted
    page (``cureus.com`` vs ``www.cureus.com``)."""
    if not candidate_url:
        return False
    try:
        candidate_host = urlsplit(candidate_url).hostname
    except ValueError:
        return False
    landing = _registrable(landing_host)
    candidate = _registrable(candidate_host)
    return landing is not None and landing == candidate


def match_title_candidate(
    slug_phrase: str, candidates: list[SourcePaper], landing_host: str
) -> SourcePaper | None:
    """Pick the confident Crossref match for a URL slug, or ``None``.

    A candidate is confident when it carries a DOI **and both** token-set ratios against the
    slug's tokens reach :data:`TITLE_MATCH_MIN_RATIO`:

    - slug-side coverage ``|A ∩ B| / |slug tokens|`` — rejects short generic titles that happen
      to be a subset of the slug (e.g. "COVID-19 Pneumonia" covers only 3 of a 14-token slug);
    - :func:`token_set_ratio` (``|A ∩ B| / min(|A|, |B|)``) — rejects candidates much longer
      than the slug.

    Publisher-truncated slugs still match the full title (slug ⊆ title ⇒ both ratios 1.0), and
    a full-length slug matches its title exactly. Among the confident candidates,
    host-consistent ones (candidate landing URL on the same registrable domain as the pasted
    page — Crossref's ``resource.primary.URL``/publisher link) win, then the higher
    ``token_set_ratio``, then slug-side coverage, then Crossref's relevance order. Host
    consistency is a bonus, never a requirement.
    """
    slug_tokens = _title_tokens(slug_phrase)
    if not slug_tokens:
        return None
    confident: list[tuple[bool, float, float, int, SourcePaper]] = []
    for position, candidate in enumerate(candidates):
        if not candidate.ids.doi or not candidate.title:
            continue
        candidate_tokens = _title_tokens(candidate.title)
        intersection = len(slug_tokens & candidate_tokens)
        slug_coverage = intersection / len(slug_tokens)
        ratio = token_set_ratio(slug_tokens, candidate_tokens)
        if slug_coverage >= TITLE_MATCH_MIN_RATIO and ratio >= TITLE_MATCH_MIN_RATIO:
            confident.append(
                (
                    _host_consistent(landing_host, candidate.landing_url),
                    ratio,
                    slug_coverage,
                    position,
                    candidate,
                )
            )
    if not confident:
        return None
    confident.sort(key=lambda entry: (not entry[0], -entry[1], -entry[2], entry[3]))
    return confident[0][4]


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


async def _fetch_page(client: httpx.AsyncClient, url: str) -> tuple[int | None, bytes | None]:
    """GET ``url``, reading at most :data:`MAX_PAGE_BYTES` bytes.

    Returns ``(status, body)``: ``body`` is ``None`` when the status is not 200 or the content
    type is not HTML (e.g. the URL points straight at a PDF); ``status`` is ``None`` on a
    transport error.
    """
    try:
        async with client.stream("GET", url) as response:
            status = response.status_code
            if status != 200:
                return status, None
            content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type and not any(hint in content_type for hint in _HTML_CONTENT_HINTS):
                return status, None
            chunks: list[bytes] = []
            remaining = MAX_PAGE_BYTES
            async for chunk in response.aiter_bytes(65536):
                if remaining <= 0:
                    break
                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
                chunks.append(chunk)
                remaining -= len(chunk)
            return status, b"".join(chunks)
    except httpx.HTTPError:
        return None, None


async def resolve_landing_page(
    target: UnresolvedUrl,
    *,
    settings: Settings,
    client: httpx.AsyncClient | None = None,
    searcher: BibliographicSearcher | None = None,
) -> LandingPageResolution:
    """Resolve a publisher landing page to an :class:`Identifier`.

    Fetches the page (the ``#...`` fragment stripped first) with
    :func:`paperz.core.http.create_http_client` (shared User-Agent, redirects followed) and
    :data:`PAGE_TIMEOUT`, unless the caller passes its own ``client`` (tests), and reads its
    meta tags. When the fetch is **refused** (401/403/429, or a bot-challenge page) or yields no
    identifier, and a ``searcher`` (the Crossref client) is given, falls back to a bibliographic
    search with the title words of the URL slug (:func:`slug_title_phrase`); a confident match
    (:func:`match_title_candidate`) continues resolution with its DOI.

    The fetchability check applies to the original ``target.url``; when
    ``settings.http_mock_url`` is set, the mock transport rewrites the request afterwards, so
    mocked publisher URLs keep working.

    Raises :class:`SourceUnavailable` when the page fetch is an **outage** (transport error or
    timeout, HTTP 5xx) — the resolve step's runner turns that into a defer, not a failure (T26).
    Refusals (401/403/429, bot-challenge pages) do not raise; they keep F1's fallback-then-
    permanent-failure behaviour.
    """
    host = (urlsplit(target.url).hostname or "").lower()
    if not is_fetchable_url(target.url):
        return LandingPageResolution(
            url=target.url, host=host, identifier=None, fetch_status=None, refused=False
        )
    # Strip the fragment before fetching (harmless — HTTP never sends it — but cleaner, and it
    # keeps mocked-URL matching in tests exact).
    parts = urlsplit(target.url)
    url = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
    own_client = client is None
    http = client if client is not None else create_http_client(settings, timeout=PAGE_TIMEOUT)
    try:
        status, page = await _fetch_page(http, url)
    finally:
        if own_client:
            await http.aclose()
    if status is None or status >= 500:
        # Outage (T26): the site is down or too slow — defer, don't fail the paper. The source
        # label is ``human`` because the URL was pasted by a user; there is no SourceName for
        # arbitrary publisher pages.
        reason = f"HTTP {status}" if status is not None else "connection error or timeout"
        raise SourceUnavailable(
            SourceName.HUMAN,
            OUTAGE_RETRY_AFTER_S,
            f"landing page {host} is unavailable ({reason})",
        )
    refused = status in _REFUSED_STATUSES if status is not None else False
    if page is not None and _looks_like_bot_challenge(page):
        refused = True
    identifier = extract_meta_identifier(page) if page is not None else None
    if identifier is None and searcher is not None:
        phrase = slug_title_phrase(url)
        if phrase is not None:
            candidates = await searcher.search_bibliographic(phrase, rows=SEARCH_ROWS)
            match = match_title_candidate(phrase, candidates, host)
            if match is not None:
                identifier = Identifier(kind=IdKind.DOI, value=match.ids.doi)
    return LandingPageResolution(
        url=url, host=host, identifier=identifier, fetch_status=status, refused=refused
    )


async def resolve_unresolved_url(
    target: UnresolvedUrl,
    *,
    settings: Settings,
    client: httpx.AsyncClient | None = None,
) -> Identifier | None:
    """Best-effort variant of :func:`resolve_landing_page`: returns the identifier, or ``None``
    when the page has no usable meta tag, cannot be fetched, or the URL is rejected by
    :func:`is_fetchable_url`.

    Unlike :func:`resolve_landing_page` (which the resolve *step* calls and which raises
    :class:`SourceUnavailable` on a landing-page outage so the queue item defers, T26), this
    helper never raises for an outage — "cannot be fetched" simply yields ``None``, its
    documented contract.
    """
    try:
        return (await resolve_landing_page(target, settings=settings, client=client)).identifier
    except SourceUnavailable:
        return None
