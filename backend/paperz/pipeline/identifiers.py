"""Identifier parsing (design §6.1, "Paste DOI / arXiv ID / URL").

Pure functions: no I/O, no settings, no network. :func:`parse_identifier` maps a pasted string
to a normalized :class:`~paperz.contracts.sources.Identifier`, or to an
:class:`~paperz.contracts.sources.UnresolvedUrl` when the URL is a publisher page that only
the resolve step can resolve (by fetching its ``citation_*`` meta tags).

The normalization rules are the ones in the ``Identifier`` docstring (``contracts/sources.py``):

- DOI: lowercase, no ``doi:`` / ``info:doi/`` / ``https://doi.org/`` prefix, percent-decoded.
  bioRxiv/medRxiv DOIs (``10.1101/...``) lose their ``vN`` version suffix.
- arXiv: new style ``2101.00001`` or old style ``hep-th/9901001``, without the ``vN`` version.
  Old-style archive prefixes keep their case (``math.GT/0309136``), as arXiv displays them.
- S2: the 40-hex-char paper id, lowercase.
- PMID: digits only. PMCID: ``PMC`` + digits, uppercase prefix.

Input that is neither an identifier nor a URL raises :class:`InvalidIdentifier`.
"""

import re
from urllib.parse import unquote, urlsplit

from paperz.contracts.sources import Identifier, IdKind, UnresolvedUrl

__all__ = ["InvalidIdentifier", "parse_identifier"]


class InvalidIdentifier(ValueError):
    """The input is neither a recognizable identifier nor a URL."""


_DOI_RE = re.compile(r"^10\.\d{2,9}/\S+$")
_BIORXIV_DOI_PREFIX_RE = re.compile(r"^10\.1101/")
_ARXIV_NEW_RE = re.compile(r"^\d{4}\.\d{4,5}$")
_ARXIV_OLD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z]{2})?/\d{7}$")
_VERSION_SUFFIX_RE = re.compile(r"[vV]\d+$")
_S2_RE = re.compile(r"^[0-9a-f]{40}$")
_PMCID_RE = re.compile(r"^PMC\d{1,9}$", re.IGNORECASE)
_PMID_RE = re.compile(r"^\d{1,8}$")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
# "doi:", "info:doi/", "arXiv: 2101.00001", "PMID: 123", ...
_PREFIX_RE = re.compile(r"^(?:info:doi/|(?:doi|arxiv|pmid|pmcid|s2)\s*:\s*)", re.IGNORECASE)
# A pasted host without a scheme, e.g. "arxiv.org/abs/2101.00001" or "doi.org/10.1038/x".
_BARE_HOST_RE = re.compile(
    r"^(?:[A-Za-z0-9-]+\.)*(?:doi\.org|arxiv\.org|biorxiv\.org|medrxiv\.org"
    r"|ncbi\.nlm\.nih\.gov|semanticscholar\.org)/",
    re.IGNORECASE,
)
_ARXIV_PATH_KINDS = {"abs", "pdf", "html", "src", "ftp"}
_BIORXIV_FILE_SUFFIXES = (".full.pdf", ".full", ".pdf")


def parse_identifier(raw: str) -> Identifier | UnresolvedUrl:
    """Parse a pasted identifier or URL into an :class:`Identifier` or :class:`UnresolvedUrl`.

    Surrounding whitespace, quotes and sentence punctuation are ignored. Raises
    :class:`InvalidIdentifier` when the input is neither a recognizable identifier nor a URL.
    """
    text = _clean(raw)
    if not text:
        raise InvalidIdentifier("empty input: expected a DOI, arXiv/S2/PMID/PMCID, or a URL")
    while (prefix := _PREFIX_RE.match(text)) is not None:
        text = _clean(text[prefix.end() :])
        if not text:
            raise InvalidIdentifier(f"no identifier after {prefix.group(0).strip()!r}")
    if _SCHEME_RE.match(text):
        return _parse_url(text)
    if _BARE_HOST_RE.match(text):
        return _parse_url("https://" + text)
    return _parse_bare(text)


def _clean(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    # Trailing sentence punctuation from a paste, never part of an identifier.
    return text.rstrip(".,;").strip()


def _parse_url(url: str) -> Identifier | UnresolvedUrl:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        raise InvalidIdentifier(f"URL without a host: {url!r}")
    if _host_is(host, "doi.org"):
        return _doi_identifier(unquote(parts.path).strip("/"))
    if _host_is(host, "arxiv.org"):
        return _arxiv_identifier(_arxiv_id_from_path(parts.path, url))
    if _host_is(host, "biorxiv.org") or _host_is(host, "medrxiv.org"):
        return _doi_identifier(_biorxiv_doi_from_path(parts.path, url))
    if _host_is(host, "ncbi.nlm.nih.gov"):
        return _ncbi_identifier(host, parts.path, url)
    if _host_is(host, "semanticscholar.org"):
        return _s2_identifier(_s2_id_from_path(parts.path, url))
    # Any other URL (publisher landing page, ...): the resolve step resolves it via meta tags.
    return UnresolvedUrl(url=url)


def _parse_bare(text: str) -> Identifier:
    # A fragment anchor copied along with a bare identifier ("10.7759/cureus.32620#ref-1") is a
    # URL fragment, not part of the identifier — strip it before matching (URL inputs are
    # handled by urlsplit in _parse_url, which already separates the fragment).
    if "#" in text:
        text = text.split("#", 1)[0]
    # A pasted DOI is often percent-encoded even without the doi.org URL around it.
    candidates = [unquote(text)] if "%" in text else []
    candidates.append(text)
    for candidate in candidates:
        identifier = _match_bare(candidate)
        if identifier is not None:
            return identifier
    raise InvalidIdentifier(f"not a recognized identifier or URL: {text!r}")


def _match_bare(candidate: str) -> Identifier | None:
    if _DOI_RE.match(candidate):
        return _doi_identifier(candidate)
    if candidate.startswith("10.") and "/" in candidate:
        # DOI-shaped input that violates the DOI syntax: report it as a bad DOI, not as
        # "unrecognized".
        return _doi_identifier(candidate)
    identifier = _match_arxiv(candidate)
    if identifier is not None:
        return identifier
    lowered = candidate.lower()
    if _S2_RE.match(lowered):
        return Identifier(kind=IdKind.S2, value=lowered)
    if _PMCID_RE.match(candidate):
        return Identifier(kind=IdKind.PMCID, value=candidate.upper())
    if _PMID_RE.match(candidate):
        return Identifier(kind=IdKind.PMID, value=candidate)
    return None


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _doi_identifier(candidate: str) -> Identifier:
    doi = candidate.strip().lower()
    if _BIORXIV_DOI_PREFIX_RE.match(doi):
        # bioRxiv/medRxiv content URLs carry the version in the DOI ("...v2"); the registered
        # DOI is the unversioned one.
        doi = _VERSION_SUFFIX_RE.sub("", doi)
    if not _DOI_RE.match(doi):
        raise InvalidIdentifier(f"not a valid DOI: {candidate!r}")
    return Identifier(kind=IdKind.DOI, value=doi)


def _arxiv_identifier(candidate: str) -> Identifier:
    identifier = _VERSION_SUFFIX_RE.sub("", candidate.strip())
    if _ARXIV_NEW_RE.match(identifier) or _ARXIV_OLD_RE.match(identifier):
        return Identifier(kind=IdKind.ARXIV, value=identifier)
    raise InvalidIdentifier(f"not a valid arXiv id: {candidate!r}")


def _match_arxiv(candidate: str) -> Identifier | None:
    try:
        return _arxiv_identifier(candidate)
    except InvalidIdentifier:
        return None


def _arxiv_id_from_path(path: str, url: str) -> str:
    # /abs/<id>, /pdf/<id>[.pdf], /html/<id> (ar5iv), also with a version: /abs/2101.00001v2
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) < 2 or segments[0].lower() not in _ARXIV_PATH_KINDS:
        raise InvalidIdentifier(f"not an arXiv abs/pdf URL: {url!r}")
    candidate = "/".join(segments[1:])
    if candidate.lower().endswith(".pdf"):
        candidate = candidate[: -len(".pdf")]
    return candidate


def _biorxiv_doi_from_path(path: str, url: str) -> str:
    # /content/10.1101/2020.05.01.123456v2[.full][.pdf]
    # /content/(biorxiv|medrxiv)/early/2018/01/01/123456[.full]  ->  10.1101/123456
    segments = [segment for segment in path.split("/") if segment]
    lowered = [segment.lower() for segment in segments]
    if "content" in lowered:
        cut = lowered.index("content") + 1
        segments, lowered = segments[cut:], lowered[cut:]
    if lowered and lowered[0] in {"biorxiv", "medrxiv"}:
        segments, lowered = segments[1:], lowered[1:]
    if not segments:
        raise InvalidIdentifier(f"not a bioRxiv/medRxiv content URL: {url!r}")
    if lowered[0] == "early":
        number = _strip_biorxiv_suffix(segments[-1])
        if not number.isdigit():
            raise InvalidIdentifier(f"not a bioRxiv/medRxiv content URL: {url!r}")
        return f"10.1101/{number}"
    return _strip_biorxiv_suffix("/".join(segments))


def _strip_biorxiv_suffix(value: str) -> str:
    value = value.strip()
    while True:
        lowered = value.lower()
        for suffix in _BIORXIV_FILE_SUFFIXES:
            if lowered.endswith(suffix):
                value = value[: -len(suffix)]
                break
        else:
            return _VERSION_SUFFIX_RE.sub("", value)


def _ncbi_identifier(host: str, path: str, url: str) -> Identifier:
    segments = [segment for segment in path.split("/") if segment]
    for segment in segments:
        if _PMCID_RE.match(segment):
            # /pmc/articles/PMC1234567/...
            return Identifier(kind=IdKind.PMCID, value=segment.upper())
    if len(segments) >= 2 and segments[0].lower() == "pubmed" and _PMID_RE.match(segments[1]):
        # www.ncbi.nlm.nih.gov/pubmed/12345678
        return Identifier(kind=IdKind.PMID, value=segments[1])
    if host.startswith("pubmed.") and segments and _PMID_RE.match(segments[0]):
        # pubmed.ncbi.nlm.nih.gov/12345678/
        return Identifier(kind=IdKind.PMID, value=segments[0])
    raise InvalidIdentifier(f"not a PubMed/PMC URL: {url!r}")


def _s2_id_from_path(path: str, url: str) -> str:
    # www.semanticscholar.org/paper/<40-hex>[/title-slug], and the api.semanticscholar.org
    # graph endpoint /graph/v1/paper/<40-hex>
    for segment in path.split("/"):
        lowered = segment.lower()
        if _S2_RE.match(lowered):
            return lowered
    raise InvalidIdentifier(f"not a Semantic Scholar paper URL: {url!r}")


def _s2_identifier(candidate: str) -> Identifier:
    lowered = candidate.lower()
    if not _S2_RE.match(lowered):
        raise InvalidIdentifier(f"not a valid Semantic Scholar paper id: {candidate!r}")
    return Identifier(kind=IdKind.S2, value=lowered)
