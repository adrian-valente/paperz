"""Identifier validation and extraction for references (design §6.1/§6.4).

GROBID sometimes reads a table number as a DOI (``<0.0010.01028/35/7``) or writes junk into
an ``idno``. Such values must never become a paper's identifier: no stub paper is ever created
from an invalid identifier, and the TEI parser drops them at extraction time
(:func:`paperz.parsing.tei._normalize_doi` / ``_normalize_arxiv`` use these helpers). The
stub-creation paths (:mod:`paperz.pipeline.references`, ``pipeline.steps.resolve``) call
:func:`sanitize_external_ids` as a backstop.

Rules (the task's): a DOI must match ``^10\\.\\d{4,9}/\\S+$`` **after normalization** (resolver
prefix stripped, percent-decoded, lowercased, bioRxiv/medRxiv version suffix stripped); an
arXiv id must be the new (``2101.00001``) or old (``hep-th/9901001``) format without version.
PMID is digits only, PMCID ``PMC`` + digits.

:func:`extract_external_ids` goes the other way: it reads the identifiers a raw reference
*carries* — in its link (``raw_url``) and in its text (``raw_reference``, ``raw_venue``) — so the
reference-resolution pass can link by identifier before any title search: arXiv ids from
``arxiv.org/abs|pdf/<id>`` links and from ``arXiv:<id>`` / ``arXiv preprint arXiv:<id>`` text,
DOIs from ``doi.org``/``dx.doi.org`` links, from ``doi:10....`` / ``DOI 10....`` text and from
publisher URLs that embed a DOI (:func:`paperz.pipeline.resolve_url.doi_from_url`), PMIDs from
``pubmed.ncbi.nlm.nih.gov/<n>`` and PMCIDs from ``.../pmc/articles/PMC<n>``. Every value is
normalized and validated with the helpers below. Two different values of the same kind in one
reference (GROBID merged two entries into one) make the reference ambiguous: that kind is
returned as unknown.
"""

import re
from urllib.parse import unquote, urlsplit

from paperz.contracts.sources import ExternalIds

__all__ = [
    "ARXIV_NEW_RE",
    "ARXIV_OLD_RE",
    "DOI_RE",
    "extract_external_ids",
    "is_valid_arxiv_id",
    "is_valid_doi",
    "is_valid_pmcid",
    "is_valid_pmid",
    "normalize_arxiv_value",
    "normalize_doi_value",
    "sanitize_external_ids",
]

#: A valid DOI after normalization (the task's rule: registrant code of 4-9 digits).
DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")

#: arXiv new-style (``2101.00001``) and old-style (``hep-th/9901001``) ids, without version.
ARXIV_NEW_RE = re.compile(r"^\d{4}\.\d{4,5}$")
ARXIV_OLD_RE = re.compile(r"^[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z]{2})?/\d{7}$")

_PMID_RE = re.compile(r"^\d{1,8}$")
_PMCID_RE = re.compile(r"^PMC\d{1,9}$", re.IGNORECASE)

_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|info:doi/|doi:\s*)", re.IGNORECASE)
_BIORXIV_DOI_PREFIX_RE = re.compile(r"^10\.1101/")
_VERSION_SUFFIX_RE = re.compile(r"[vV]\d+$")
_ARXIV_PREFIX_RE = re.compile(r"^\s*(?:arxiv|corr)\s*[:,]?\s*(?:abs/)?", re.IGNORECASE)
_ARXIV_CATEGORY_RE = re.compile(r"\[[A-Za-z0-9.\-]+\]\s*$")


def normalize_doi_value(value: str) -> str | None:
    """The normalized DOI of a raw value (resolver prefix stripped, percent-decoded,
    lowercased, bioRxiv version suffix stripped), or ``None`` when it is not a valid DOI
    (:data:`DOI_RE`)."""
    candidate = unquote(value.strip()) if "%" in value else value.strip()
    candidate = _DOI_PREFIX_RE.sub("", candidate).strip().lower()
    if _BIORXIV_DOI_PREFIX_RE.match(candidate):
        candidate = _VERSION_SUFFIX_RE.sub("", candidate)
    return candidate if DOI_RE.match(candidate) else None


def normalize_arxiv_value(value: str) -> str | None:
    """The normalized arXiv id of a raw value ("arXiv:"/"CoRR abs/" prefixes, category
    suffix and version stripped), or ``None`` when it is not a valid arXiv id."""
    candidate = _ARXIV_CATEGORY_RE.sub("", _ARXIV_PREFIX_RE.sub("", value.strip()))
    candidate = _VERSION_SUFFIX_RE.sub("", candidate).strip()
    return candidate if is_valid_arxiv_id(candidate) else None


def is_valid_doi(value: str | None) -> bool:
    """Whether ``value`` is already a valid (normalized) DOI."""
    return value is not None and DOI_RE.match(value) is not None


def is_valid_arxiv_id(value: str | None) -> bool:
    """Whether ``value`` is a valid arXiv id (new or old format, no version)."""
    return value is not None and (
        ARXIV_NEW_RE.match(value) is not None or ARXIV_OLD_RE.match(value) is not None
    )


def is_valid_pmid(value: str | None) -> bool:
    return value is not None and _PMID_RE.match(value) is not None


def is_valid_pmcid(value: str | None) -> bool:
    return value is not None and _PMCID_RE.match(value) is not None


def sanitize_external_ids(ids: ExternalIds) -> ExternalIds:
    """``ids`` with every invalid identifier dropped — the backstop the stub-creation paths
    apply before ``upsert_paper``: a stub paper is never created from an invalid identifier."""
    return ExternalIds(
        doi=ids.doi if is_valid_doi(ids.doi) else None,
        arxiv_id=ids.arxiv_id if is_valid_arxiv_id(ids.arxiv_id) else None,
        s2_id=ids.s2_id
        if ids.s2_id is not None and re.fullmatch(r"[0-9a-f]{40}", ids.s2_id)
        else None,
        pmid=ids.pmid if is_valid_pmid(ids.pmid) else None,
        pmcid=(ids.pmcid.upper() if ids.pmcid is not None else None)
        if is_valid_pmcid(ids.pmcid)
        else None,
    )


# --- extraction from a raw reference's link and text ------------------------------
#
# A raw reference carries identifiers in its link (``citations.raw_url``) and in its text
# (``raw_reference`` / ``raw_venue``): "arXiv:2101.00001", "https://doi.org/10.1038/x",
# "DOI 10.1145/3442188.3445922", "pubmed.ncbi.nlm.nih.gov/12345678", ... The identifier stage
# of reference resolution links by these before any title search.

#: An http(s) URL inside a raw reference string.
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"'\[\]()]+", re.IGNORECASE)

#: A DOI written in text: "doi:10.1038/x", "DOI 10.1038/x", "DOI: 10.1038/x."
_TEXT_DOI_RE = re.compile(r"\bdoi\s*[:\-]?\s*(10\.\d{4,9}/[^\s,;)\]]+)", re.IGNORECASE)

#: An arXiv id written in text after an "arXiv"/"CoRR" marker, with an optional "preprint",
#: colon, "abs/" and version: "arXiv:2101.00001", "arXiv preprint arXiv:hep-th/9901001v2".
_ARXIV_ID_PATTERN = r"(?:\d{4}\.\d{4,5}|[A-Za-z][A-Za-z0-9-]*(\.[A-Za-z]{2})?/\d{7})(?:[vV]\d+)?"
_TEXT_ARXIV_RE = re.compile(
    r"\b(?:arxiv|corr)\s*(?:preprint\s*)?[:]?\s*(?:abs/)?(" + _ARXIV_ID_PATTERN + r")",
    re.IGNORECASE,
)

#: arXiv path kinds whose next segment is the id: /abs/<id>, /pdf/<id>[.pdf], ...
_ARXIV_PATH_KINDS = frozenset({"abs", "pdf", "html", "src", "ftp"})


def _host_is(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def _arxiv_id_from_url_path(path: str) -> str | None:
    segments = [segment for segment in path.split("/") if segment]
    if len(segments) < 2 or segments[0].lower() not in _ARXIV_PATH_KINDS:
        return None
    candidate = "/".join(segments[1:])
    if candidate.lower().endswith(".pdf"):
        candidate = candidate[: -len(".pdf")]
    return normalize_arxiv_value(candidate)


def _ncbi_ids_from_url(host: str, path: str) -> tuple[str | None, str | None]:
    """``(pmid, pmcid)`` of a PubMed/PMC URL: ``pubmed.ncbi.nlm.nih.gov/<n>``,
    ``.../pubmed/<n>`` and ``.../pmc/articles/PMC<n>`` (any ncbi.nlm.nih.gov subdomain)."""
    if not _host_is(host, "ncbi.nlm.nih.gov"):
        return None, None
    segments = [segment for segment in path.split("/") if segment]
    pmid: str | None = None
    pmcid: str | None = None
    for segment in segments:
        if is_valid_pmcid(segment):
            pmcid = segment.upper()
    if segments and segments[0].lower() == "pubmed" and len(segments) >= 2:
        pmid = segments[1] if is_valid_pmid(segments[1]) else None
    elif host.startswith("pubmed.") and segments and is_valid_pmid(segments[0]):
        pmid = segments[0]
    return pmid, pmcid


def _extract_from_url(
    url: str, *, dois: set[str], arxivs: set[str], pmids: set[str], pmcids: set[str]
) -> None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return
    host = (parts.hostname or "").lower()
    if not host:
        return
    if _host_is(host, "arxiv.org"):
        arxiv_id = _arxiv_id_from_url_path(parts.path)
        if arxiv_id is not None:
            arxivs.add(arxiv_id)
        return
    if _host_is(host, "doi.org"):
        doi = normalize_doi_value(unquote(parts.path).strip("/"))
        if doi is not None:
            dois.add(doi)
        return
    pmid, pmcid = _ncbi_ids_from_url(host, parts.path)
    if pmid is not None:
        pmids.add(pmid)
    if pmcid is not None:
        pmcids.add(pmcid)
    # A publisher URL that embeds a DOI (dl.acm.org/doi/10.1145/..., .../article/10.1038/...
    # with trailing view segments, doi=... query parameter): the same extraction the resolve
    # step runs on a pasted URL.
    from paperz.pipeline.resolve_url import doi_from_url

    identifier = doi_from_url(url)
    if identifier is not None:
        dois.add(identifier.value)


def _extract_from_text(text: str, *, dois: set[str], arxivs: set[str]) -> None:
    for match in _TEXT_DOI_RE.finditer(text):
        doi = normalize_doi_value(match.group(1).rstrip(".,;:"))
        if doi is not None:
            dois.add(doi)
    for match in _TEXT_ARXIV_RE.finditer(text):
        arxiv_id = normalize_arxiv_value(match.group(1))
        if arxiv_id is not None:
            arxivs.add(arxiv_id)


def extract_external_ids(
    raw_url: str | None, raw_reference: str | None, raw_venue: str | None
) -> ExternalIds:
    """The identifiers a raw reference carries, read from its link (``raw_url``) and its text
    (``raw_reference``, ``raw_venue``) — see the module docstring for the accepted forms.

    Every value is normalized and validated with the helpers above. When one reference holds
    **two different values of the same kind** (GROBID merged two entries into one biblStruct),
    the reference is ambiguous and that kind is returned as unknown — it must not link to either.
    """
    dois: set[str] = set()
    arxivs: set[str] = set()
    pmids: set[str] = set()
    pmcids: set[str] = set()
    urls: list[str] = []
    if raw_url:
        urls.append(raw_url)
    for text in (raw_reference, raw_venue):
        if text:
            urls.extend(_URL_IN_TEXT_RE.findall(text))
    for url in urls:
        _extract_from_url(url, dois=dois, arxivs=arxivs, pmids=pmids, pmcids=pmcids)
    for text in (raw_reference, raw_venue):
        if text:
            _extract_from_text(text, dois=dois, arxivs=arxivs)
    return ExternalIds(
        doi=next(iter(dois)) if len(dois) == 1 else None,
        arxiv_id=next(iter(arxivs)) if len(arxivs) == 1 else None,
        pmid=next(iter(pmids)) if len(pmids) == 1 else None,
        pmcid=next(iter(pmcids)) if len(pmcids) == 1 else None,
    )
