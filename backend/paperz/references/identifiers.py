"""Identifier validation for references (R6, design §6.1/§6.4).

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
"""

import re
from urllib.parse import unquote

from paperz.contracts.sources import ExternalIds

__all__ = [
    "ARXIV_NEW_RE",
    "ARXIV_OLD_RE",
    "DOI_RE",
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
