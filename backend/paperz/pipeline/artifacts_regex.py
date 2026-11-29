"""Regex artifact pass over the parsed full text (design §6.4 step 5a; T20).

The first of the two artifact passes: precise regexes over every section's text (and the raw
strings of the reference list) find **dataset DOIs** (Zenodo, Figshare, Dryad, OSF), **accession
numbers** (GEO ``GSE``/``GSM``, SRA ``SRR``/``SRP``/``SRX``/``SRS`` and ``PRJNA``/``PRJEB``/...,
ENA ``ER*``, ArrayExpress ``E-MTAB-``, ProteomeXchange ``PXD``, PDB ids **in context**) and
**code repository URLs** (GitHub, GitLab, HuggingFace, Bitbucket).

Hits are stored directly as ``artifacts`` rows with ``source = regex_extracted``
(:class:`~paperz.contracts.domain.SourceName.REGEX_EXTRACTED`), ``label`` = the matched text plus
the section kind it was found in (``references`` for hits in the reference list, so a cited tool's
repository is recognisable as such), and a first-guess ``kind`` (``dataset``/``code``). There is no
separate candidates table (T14 schema decision, see ``paperz.models.papers.Artifact``): the T21b
LLM pass confirms/relabels/drops these rows, writing ``source = llm_extracted`` rows deduplicated
by ``(paper_id, url)``.

:func:`store_regex_artifacts` is idempotent: it deletes the paper's ``regex_extracted`` rows and
re-inserts the hits, but **never deletes or duplicates human/LLM rows** — a hit whose URL is
already present from another source is skipped, so the passes dedupe by ``(paper_id, url)``.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from paperz.contracts.domain import ArtifactKind, SourceName
from paperz.contracts.parsing import ParsedSection
from paperz.models.papers import Artifact

__all__ = ["ArtifactHit", "extract_artifact_hits", "store_regex_artifacts"]

#: Label section marker for hits found in the reference list rather than a body section.
REFERENCES_LABEL = "references"


@dataclass(frozen=True)
class ArtifactHit:
    """One regex hit, ready to become an ``artifacts`` row."""

    url: str
    kind: ArtifactKind
    label: str
    match: str


# --- dataset DOIs (registrant prefixes, so a random "10.xxxx/..." is not a hit) ---------------

_DOI_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b10\.5281/zenodo\.\d+\b", re.IGNORECASE), "https://doi.org/{m}"),
    (re.compile(r"\b10\.6084/m9\.figshare\.\d+\b", re.IGNORECASE), "https://doi.org/{m}"),
    (
        re.compile(r"\b10\.5061/dryad\.[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*\b", re.IGNORECASE),
        "https://doi.org/{m}",
    ),
    (re.compile(r"\b10\.17605/osf\.io/[A-Za-z0-9]+\b", re.IGNORECASE), "https://doi.org/{m}"),
)

# --- accession numbers ------------------------------------------------------------------------

# Accessions are case-insensitive (they appear lowercased in URLs and copy-paste), so the
# patterns are IGNORECASE and the match is uppercased — which also makes the hit URL (and thus
# the (paper_id, url) dedup) case-insensitive. Accession ids are >= 4 digits in practice, which
# keeps random 3-letter+digits words (e.g. "GSM900" in a telecom sense) from matching too easily.
_ACCESSION_PATTERNS: tuple[tuple[re.Pattern[str], str, ArtifactKind], ...] = (
    # (regex, url template, kind)
    (
        re.compile(r"\bGSE\d{4,}\b", re.IGNORECASE),
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\bGSM\d{4,}\b", re.IGNORECASE),
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\b(?:SRR|SRX|SRS|SRP)\d{4,}\b", re.IGNORECASE),
        "https://www.ncbi.nlm.nih.gov/sra/{m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\bPRJ(?:NA|EB|DA|DB)\d{3,}\b", re.IGNORECASE),
        "https://www.ncbi.nlm.nih.gov/bioproject/{m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\b(?:ERR|ERP|ERS|ERX|ERZ)\d{4,}\b", re.IGNORECASE),
        "https://www.ebi.ac.uk/ena/browser/view/{m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\bE-MTAB-\d+\b", re.IGNORECASE),
        "https://www.ebi.ac.uk/arrayexpress/experiments/{m}",
        ArtifactKind.DATASET,
    ),
    (
        re.compile(r"\bPXD\d{4,}\b", re.IGNORECASE),
        "https://proteomecentral.proteomexchange.org/cgi-bin/dataset?ID={m}",
        ArtifactKind.DATASET,
    ),
)

#: PDB ids are 4 chars starting with a digit and containing at least one letter (a pure year
#: like "2019" near "protein data bank" is not an accession) — only counted when "pdb"/"protein
#: data bank" appears close by (otherwise every hex-ish token would match).
_PDB_ID_RE = re.compile(r"\b([1-9][A-Za-z0-9]{3})\b")
_PDB_HAS_LETTER_RE = re.compile(r"[A-Za-z]")
_PDB_CONTEXT_RE = re.compile(r"\b(?:pdb|protein\s+data\s+bank)\b", re.IGNORECASE)
_PDB_CONTEXT_WINDOW = 60

# --- code repository URLs ---------------------------------------------------------------------

_REPO_HOSTS: tuple[tuple[str, str], ...] = (
    ("github.com", "https://github.com/{o}/{r}"),
    ("gitlab.com", "https://gitlab.com/{o}/{r}"),
    ("bitbucket.org", "https://bitbucket.org/{o}/{r}"),
)

_SEGMENT = r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,60}[A-Za-z0-9])?"
# The host is left-anchored with a lookbehind: the char before the (optional scheme/www prefix
# and the) host must not be a word char, "." or "-", so look-alike hosts like "evilgithub.com" or
# "my-gitlab.com" do not match inside the host and store a wrong-repo URL.
_HOST_ANCHOR = r"(?<![\w.-])(?:https?://)?(?:www\.)?"
_REPO_RES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (
        re.compile(
            rf"{_HOST_ANCHOR}{re.escape(host)}/({_SEGMENT})/({_SEGMENT})",
            re.IGNORECASE,
        ),
        template,
    )
    for host, template in _REPO_HOSTS
)
_HF_RE = re.compile(
    rf"{_HOST_ANCHOR}huggingface\.co/(?:(datasets|models|spaces)/)?({_SEGMENT})/({_SEGMENT})",
    re.IGNORECASE,
)


def _repo_url(template: str, owner: str, repo: str) -> str:
    repo = repo.rstrip(".")
    if repo.lower().endswith(".git"):
        repo = repo[: -len(".git")]
    return template.format(o=owner, r=repo)


def _scan(text: str, section_label: str) -> list[ArtifactHit]:
    """All hits in one text, labeled with ``section_label``."""
    hits: list[ArtifactHit] = []

    def add(match: str, url: str, kind: ArtifactKind) -> None:
        hits.append(
            ArtifactHit(url=url, kind=kind, label=f"{match} ({section_label})", match=match)
        )

    for pattern, template in _DOI_PATTERNS:
        for m in pattern.finditer(text):
            add(m.group(0).lower(), template.format(m=m.group(0).lower()), ArtifactKind.DATASET)
    for pattern, template, kind in _ACCESSION_PATTERNS:
        for m in pattern.finditer(text):
            accession = m.group(0).upper()  # case-insensitive accession, canonical case
            add(accession, template.format(m=accession), kind)
    for m in _PDB_ID_RE.finditer(text):
        pdb_id = m.group(1)
        if not _PDB_HAS_LETTER_RE.search(pdb_id):
            continue  # e.g. a year "(2019)" near "Protein Data Bank"
        window = text[max(0, m.start() - _PDB_CONTEXT_WINDOW) : m.end() + _PDB_CONTEXT_WINDOW]
        if _PDB_CONTEXT_RE.search(window):
            pdb_id = pdb_id.upper()
            add(pdb_id, f"https://www.rcsb.org/structure/{pdb_id}", ArtifactKind.DATASET)
    for pattern, template in _REPO_RES:
        for m in pattern.finditer(text):
            add(
                m.group(0),
                _repo_url(template, m.group(1), m.group(2)),
                ArtifactKind.CODE,
            )
    for m in _HF_RE.finditer(text):
        prefix, owner, name = m.group(1), m.group(2), m.group(3)
        url = f"https://huggingface.co/{prefix + '/' if prefix else ''}{owner}/{name}"
        kind = ArtifactKind.DATASET if prefix == "datasets" else ArtifactKind.CODE
        add(m.group(0), url, kind)
    return hits


def extract_artifact_hits(
    sections: Sequence[ParsedSection],
    reference_texts: Sequence[str] = (),
) -> list[ArtifactHit]:
    """Run the regex pass over the parsed sections and the raw reference strings.

    Hits are deduplicated by URL (first occurrence wins, keeping its section label); hits found in
    a reference's raw string are labeled ``references``.
    """
    by_url: dict[str, ArtifactHit] = {}
    for section in sections:
        if not section.text.strip():
            continue
        for hit in _scan(section.text, section.kind.value):
            by_url.setdefault(hit.url, hit)
    for raw in reference_texts:
        if not raw or not raw.strip():
            continue
        for hit in _scan(raw, REFERENCES_LABEL):
            by_url.setdefault(hit.url, hit)
    return list(by_url.values())


async def store_regex_artifacts(
    session: AsyncSession, paper_id: UUID, hits: Sequence[ArtifactHit]
) -> int:
    """REPLACE the paper's ``regex_extracted`` artifact rows with ``hits`` (idempotent re-parse).

    Rows from other sources (``llm_extracted``, ``human``, PDFs, landing URLs) are never deleted,
    and a hit whose URL already exists from another source is not inserted again — the two passes
    dedupe by ``(paper_id, url)``. Returns the number of rows inserted.
    """
    existing = (
        await session.execute(
            select(Artifact.url, Artifact.source).where(
                Artifact.paper_id == paper_id, Artifact.url.is_not(None)
            )
        )
    ).all()
    kept_urls = {url for url, source in existing if source != SourceName.REGEX_EXTRACTED}
    await session.execute(
        delete(Artifact).where(
            Artifact.paper_id == paper_id, Artifact.source == SourceName.REGEX_EXTRACTED
        )
    )
    await session.flush()
    inserted = 0
    for hit in hits:
        if hit.url in kept_urls:
            continue
        session.add(
            Artifact(
                paper_id=paper_id,
                kind=hit.kind,
                url=hit.url,
                source=SourceName.REGEX_EXTRACTED,
                label=hit.label,
            )
        )
        kept_urls.add(hit.url)
        inserted += 1
    await session.flush()
    return inserted
