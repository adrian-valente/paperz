"""PubMed E-utilities client plus the PMC open-access PDF lookup (design §6.2, §13.2).

Metadata comes from ``esummary.fcgi?db=pubmed`` (JSON) and ``efetch.fcgi?db=pubmed`` (XML, for
the abstract and any reference list). Every request carries ``tool=paperz`` and, when
configured, the contact ``email`` and NCBI ``api_key`` (3 req/s without a key, 10 with one —
the shared ``pubmed`` token bucket, see :mod:`paperz.core.ratelimit`).

For papers with a PMCID, :meth:`PubMedClient.pmc_oa_pdf` looks up the open-access PDF through
Europe PMC's REST API (``PMC<id>`` search, ``resultType=core``), which mirrors PMC's OA subset
and reports ``isOpenAccess`` plus a Europe PMC PDF link. NCBI's own ``oa.fcgi`` web service was
retired in 2026 and the PMC web PDFs sit behind a bot challenge, so Europe PMC is the working
route to the same PMC OA subset; candidates still go through the download validation.

R3 (citation keys): :meth:`PubMedClient.ecitmatch` matches title-less references through NCBI's
**ECitMatch** (``ecitmatch.cgi?db=pubmed&retmode=xml``, ``bdata`` lines
``journal|year|volume|first_page|author|key|``, batched), and :meth:`PubMedClient.citation_records`
checks the found PMIDs through one esummary batch, so the acceptance rule runs on PubMed's own
record (authors, year, volume, pages, journal and its ISO abbreviation).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from lxml import etree

from paperz.contracts.domain import SourceName
from paperz.contracts.sources import (
    ExternalIds,
    Identifier,
    IdKind,
    PdfCandidate,
    SourceAuthor,
    SourceError,
    SourcePaper,
    SourceRef,
)
from paperz.core.http import SourceHttpClient
from paperz.references.citation_match import (
    CitationCandidate,
    first_page_of,
    normalize_surname,
)
from paperz.sources.base import BaseSourceClient, element_text

EUTILS_BASE_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
EUROPEPMC_BASE_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest"
PUBMED_URL = "https://pubmed.ncbi.nlm.nih.gov"

#: How many citations one ECitMatch request carries (``bdata`` lines).
ECITMATCH_BATCH = 25

#: How many PMIDs one esummary request carries.
ESUMMARY_BATCH = 200


def _article_ids(record: dict[str, Any]) -> ExternalIds:
    ids = ExternalIds()
    for entry in record.get("articleids") or []:
        if not isinstance(entry, dict):
            continue
        idtype, value = entry.get("idtype"), entry.get("value")
        if not isinstance(value, str):
            continue
        if idtype == "doi":
            ids = ids.model_copy(update={"doi": value.lower()})
        elif idtype == "pmc":
            ids = ids.model_copy(update={"pmcid": value.upper()})
        elif idtype in ("pubmed", "pmid"):
            ids = ids.model_copy(update={"pmid": value})
    return ids


def _year_from_pubdate(pubdate: str) -> int | None:
    for token in pubdate.replace(",", " ").split():
        if token.isdigit() and len(token) == 4:
            return int(token)
    return None


_PAREN_RE = re.compile(r"\([^)]*\)")


def journal_for_ecitmatch(venue: str | None) -> str:
    """The journal field of an ECitMatch ``bdata`` line: parentheticals such as
    ``"(London)"`` dropped, periods replaced by spaces, whitespace collapsed
    (``"J. Physiol. (London)"`` -> ``"J Physiol"``)."""
    if not venue:
        return ""
    text = _PAREN_RE.sub(" ", venue).replace(".", " ")
    return " ".join(text.split())


def _pubmed_surname(name: str) -> str:
    """The normalized surname of a PubMed author name (``"Hubel DH"`` — the surname is the
    *first* token; a ``CollectiveName`` is a single token)."""
    tokens = name.split()
    return normalize_surname(tokens[0]) if tokens else ""


@dataclass(frozen=True)
class EcitMatchCitation:
    """One citation to match through NCBI ECitMatch, in the service's ``bdata`` shape:
    ``journal|year|volume|first_page|author|key|`` (the key is echoed back with the answer)."""

    journal: str
    year: str
    volume: str
    first_page: str
    author: str
    key: str

    def bdata_line(self) -> str:
        return (
            f"{journal_for_ecitmatch(self.journal)}|{self.year}|{self.volume}|"
            f"{self.first_page}|{self.author}|{self.key}|"
        )


def _parse_ecitmatch(text: str, keys: set[str]) -> dict[str, str | None]:
    """Parse an ECitMatch answer: one line per query, the input line echoed with the PMID
    appended in the rightmost field; a miss carries ``NOT_FOUND``, ``AMBIGUOUS`` or
    ``INVALID_JOURNAL`` there instead. Returns ``{key: pmid | None}`` — ``None`` for every miss."""
    out: dict[str, str | None] = {}
    for line in text.splitlines():
        if "|" not in line:
            continue
        parts = line.split("|")
        for index, part in enumerate(parts):
            if part in keys:
                result = parts[index + 1].strip() if index + 1 < len(parts) else ""
                out[part] = result if result.isdigit() else None
                break
    return out


def _ref_author(author: etree._Element) -> str:
    """One PubMed reference author: ``LastName ForeName``, or a ``CollectiveName``."""
    collective = (author.findtext("CollectiveName") or "").strip()
    if collective:
        return collective
    last = (author.findtext("LastName") or "").strip()
    fore = (author.findtext("ForeName") or author.findtext("Initials") or "").strip()
    return " ".join(part for part in (last, fore) if part)


class PubMedClient(BaseSourceClient):
    """``SourceClient`` for PubMed. Supports PMID and PMCID identifiers."""

    def __init__(
        self,
        http: SourceHttpClient,
        *,
        base_url: str = EUTILS_BASE_URL,
        europepmc_url: str = EUROPEPMC_BASE_URL,
        tool: str = "paperz",
        email: str | None = None,
        api_key: str | None = None,
    ) -> None:
        super().__init__(http, name=SourceName.PUBMED)
        self._base_url = base_url.rstrip("/")
        self._europepmc_url = europepmc_url.rstrip("/")
        self._tool = tool
        self._email = email
        # Scrubbed from cache keys by core.http; never logged.
        self._api_key = api_key

    def supports(self, identifier: Identifier) -> bool:
        return identifier.kind in (IdKind.PMID, IdKind.PMCID)

    def _params(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        params = {"tool": self._tool, "retmode": "json"}
        if self._email:
            params["email"] = self._email
        if self._api_key:
            params["api_key"] = self._api_key
        if extra:
            params.update(extra)
        return params

    async def get_paper(self, identifier: Identifier) -> SourcePaper | None:
        self._check_supported(identifier)
        if identifier.kind == IdKind.PMCID:
            return await self._get_by_pmcid(identifier.value)
        return await self._get_by_pmid(identifier.value)

    async def get_papers(self, identifiers: list[Identifier]) -> list[SourcePaper | None]:
        """Batch lookup, same order as the input. PMIDs are fetched in **one** esummary +
        **one** efetch call (NCBI accepts comma-separated ids); other identifier kinds loop
        :meth:`get_paper`."""
        self._check_supported_list(identifiers)
        out: list[SourcePaper | None] = [None] * len(identifiers)
        pmid_indexes = [
            (i, ident.value) for i, ident in enumerate(identifiers) if ident.kind == IdKind.PMID
        ]
        if pmid_indexes:
            papers = await self._get_by_pmids([value for _, value in pmid_indexes])
            for (i, _pmid), paper in zip(pmid_indexes, papers, strict=True):
                out[i] = paper
        for i, ident in enumerate(identifiers):
            if ident.kind == IdKind.PMID or out[i] is not None:
                continue
            out[i] = await self.get_paper(ident)
        return out

    def _check_supported_list(self, identifiers: list[Identifier]) -> None:
        for ident in identifiers:
            self._check_supported(ident)

    def _paper_from_summary(self, record: dict[str, Any], fallback_pmid: str) -> SourcePaper:
        """The metadata part of one esummary record (no efetch yet)."""
        ids = _article_ids(record)
        if not ids.pmid:
            ids = ids.model_copy(update={"pmid": fallback_pmid})
        title = record.get("title")
        pubdate = record.get("pubdate")
        year = _year_from_pubdate(pubdate) if isinstance(pubdate, str) else None
        authors = [
            SourceAuthor(name=a["name"])
            for a in record.get("authors") or []
            if isinstance(a, dict) and isinstance(a.get("name"), str)
        ]
        return SourcePaper(
            source=SourceName.PUBMED,
            ids=ids,
            title=title if isinstance(title, str) else None,
            authors=authors,
            year=year,
            venue=record.get("source") if isinstance(record.get("source"), str) else None,
            landing_url=f"{PUBMED_URL}/{fallback_pmid}/",
            publication_date=self._pubdate_to_date(pubdate),
        )

    async def _get_by_pmids(self, pmids: list[str]) -> list[SourcePaper | None]:
        """Several PMIDs in one esummary + one efetch call (NCBI's ``id`` accepts a
        comma-separated list); same order as the input. Unknown PMIDs come back as ``None``."""
        if not pmids:
            return []
        summary = await self._http.request_json(
            "GET",
            f"{self._base_url}/esummary.fcgi",
            params=self._params({"db": "pubmed", "id": ",".join(pmids)}),
        )
        result = summary.get("result") if isinstance(summary, dict) else None
        uids = result.get("uids") if isinstance(result, dict) else None
        if not isinstance(uids, list):
            return [None] * len(pmids)
        by_pmid: dict[str, SourcePaper] = {}
        for uid in uids:
            record = result.get(str(uid)) if isinstance(result, dict) else None
            if not isinstance(record, dict):
                continue
            paper = self._paper_from_summary(record, str(uid))
            if paper.ids.pmid:
                by_pmid[paper.ids.pmid] = paper
        abstracts, references = await self._efetch_many(pmids)
        out: list[SourcePaper | None] = []
        for pmid in pmids:
            found_paper = by_pmid.get(pmid)
            if found_paper is None:
                out.append(None)
                continue
            abstract, refs = abstracts.get(pmid), references.get(pmid)
            paper = found_paper.model_copy(update={"abstract": abstract, "references": refs})
            if paper.ids.pmcid:
                candidate = await self.pmc_oa_pdf(paper.ids.pmcid)
                if candidate is not None:
                    paper = paper.model_copy(
                        update={"pdf_candidates": [*paper.pdf_candidates, candidate]}
                    )
            out.append(paper)
        return out

    async def _get_by_pmid(self, pmid: str) -> SourcePaper | None:
        papers = await self._get_by_pmids([pmid])
        return papers[0]

    async def _get_by_pmcid(self, pmcid: str) -> SourcePaper | None:
        numeric = pmcid.removeprefix("PMC")
        summary = await self._http.request_json(
            "GET",
            f"{self._base_url}/esummary.fcgi",
            params=self._params({"db": "pmc", "id": numeric}),
        )
        result = summary.get("result") if isinstance(summary, dict) else None
        uids = result.get("uids") if isinstance(result, dict) else None
        if not isinstance(uids, list) or not uids:
            return None
        record = result.get(str(uids[0])) if isinstance(result, dict) else None
        if not isinstance(record, dict):
            return None
        ids = _article_ids(record)
        if not ids.pmcid:
            ids = ids.model_copy(update={"pmcid": pmcid})
        pmid = ids.pmid
        if pmid:
            paper = await self._get_by_pmid(pmid)
            if paper is not None:
                if not paper.ids.pmcid:
                    paper = paper.model_copy(
                        update={"ids": paper.ids.model_copy(update={"pmcid": pmcid})}
                    )
                return paper
        # No linked PMID: build a minimal record from the PMC summary itself.
        title = record.get("title")
        return SourcePaper(
            source=SourceName.PUBMED,
            ids=ids,
            title=title if isinstance(title, str) else None,
            authors=[
                SourceAuthor(name=a["name"])
                for a in record.get("authors") or []
                if isinstance(a, dict) and isinstance(a.get("name"), str)
            ],
            venue=record.get("journal_title")
            if isinstance(record.get("journal_title"), str)
            else None,
            landing_url=f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}",
            pdf_candidates=[c for c in [await self.pmc_oa_pdf(pmcid)] if c is not None],
        )

    @staticmethod
    def _pubdate_to_date(pubdate: str | None) -> date | None:
        if not pubdate:
            return None
        months = {
            "jan": 1,
            "feb": 2,
            "mar": 3,
            "apr": 4,
            "may": 5,
            "jun": 6,
            "jul": 7,
            "aug": 8,
            "sep": 9,
            "oct": 10,
            "nov": 11,
            "dec": 12,
        }
        tokens = pubdate.replace(",", " ").lower().split()
        year = next((int(t) for t in tokens if t.isdigit() and len(t) == 4), None)
        if year is None:
            return None
        month = next((months[t[:3]] for t in tokens if t[:3] in months), 1)
        day = next((int(t) for t in tokens if t.isdigit() and len(t) != 4), 1)
        try:
            return date(year, month, day)
        except ValueError:
            return date(year, 1, 1)

    async def _efetch_many(
        self, pmids: list[str]
    ) -> tuple[dict[str, str | None], dict[str, list[SourceRef] | None]]:
        """Abstracts and reference lists for several PMIDs from **one** efetch call (NCBI's
        ``id`` accepts a comma-separated list), keyed by PMID."""
        if not pmids:
            return {}, {}
        response = await self._http.request(
            "GET",
            f"{self._base_url}/efetch.fcgi",
            params=self._params({"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}),
        )
        if response.status_code == 404:
            return {}, {}
        if not 200 <= response.status_code < 300:
            raise SourceError(
                SourceName.PUBMED, f"efetch for {pmids} -> HTTP {response.status_code}"
            )
        try:
            root = etree.fromstring(response.content)
        except etree.XMLSyntaxError as exc:
            raise SourceError(
                SourceName.PUBMED, f"efetch for {pmids}: invalid XML ({exc})"
            ) from exc
        abstracts: dict[str, str | None] = {}
        references: dict[str, list[SourceRef] | None] = {}
        for article in root.iter("PubmedArticle"):
            pmid_node = article.find("MedlineCitation/PMID")
            pmid = (pmid_node.text or "").strip() if pmid_node is not None else ""
            if not pmid:
                continue
            abstract_parts = [
                " ".join(element_text(node).split()) for node in article.iter("AbstractText")
            ]
            abstracts[pmid] = " ".join(part for part in abstract_parts if part) or None
            ref_list = next(article.iter("ReferenceList"), None)
            refs: list[SourceRef] | None = None
            if ref_list is not None:
                refs = []
                for ref in ref_list.iter("Reference"):
                    title_node = next(ref.iter("ArticleTitle"), None)
                    citation = next(ref.iter("Citation"), None)
                    if citation is None:
                        citation = next(ref.iter("CitationText"), None)
                    year_node = next(ref.iter("Year"), None)
                    year_text = year_node.text if year_node is not None else None
                    year = int(year_text) if year_text is not None and year_text.isdigit() else None
                    ids = ExternalIds()
                    for article_id in ref.iter("ArticleId"):
                        id_type, value = article_id.get("IdType"), article_id.text
                        if not value:
                            continue
                        if id_type == "doi":
                            ids = ids.model_copy(update={"doi": value.lower()})
                        elif id_type == "pmc":
                            ids = ids.model_copy(update={"pmcid": value.upper()})
                        elif id_type in ("pubmed", "pmid"):
                            ids = ids.model_copy(update={"pmid": value})
                    refs.append(
                        SourceRef(
                            ids=ids,
                            title=element_text(title_node).strip()
                            if title_node is not None
                            else None,
                            year=year,
                            authors=[name for name in map(_ref_author, ref.iter("Author")) if name],
                            raw=element_text(citation).strip() if citation is not None else None,
                        )
                    )
            references[pmid] = refs
        return abstracts, references

    async def _efetch(self, pmid: str) -> tuple[str | None, list[SourceRef] | None]:
        """Abstract and reference list from the PubMed XML record (``None`` when absent)."""
        abstracts, references = await self._efetch_many([pmid])
        return abstracts.get(pmid), references.get(pmid)

    async def get_references(self, identifier: Identifier) -> list[SourceRef] | None:
        self._check_supported(identifier)
        if identifier.kind == IdKind.PMCID:
            paper = await self._get_by_pmcid(identifier.value)
        else:
            paper = await self._get_by_pmid(identifier.value)
        return None if paper is None else paper.references

    async def pmc_oa_pdf(self, pmcid: str) -> PdfCandidate | None:
        """Look up the open-access PDF of ``pmcid`` in PMC's OA subset via Europe PMC.

        Returns the Europe PMC PDF URL when the record is open access and has a PDF,
        else ``None``. Europe PMC rate limit is generous; we keep it inside the NCBI
        token bucket (same ``pubmed`` source).
        """
        numeric = pmcid.removeprefix("PMC")
        data = await self._http.request_json(
            "GET",
            f"{self._europepmc_url}/search",
            params={"query": numeric, "format": "json", "resultType": "core"},
        )
        if not isinstance(data, dict):
            raise SourceError(SourceName.PUBMED, "Europe PMC search: expected a JSON object")
        result_list = data.get("resultList")
        results = result_list.get("result") if isinstance(result_list, dict) else None
        if not isinstance(results, list):
            raise SourceError(SourceName.PUBMED, "Europe PMC search: malformed response")
        record = next((r for r in results if isinstance(r, dict) and r.get("pmcid") == pmcid), None)
        if record is None or record.get("isOpenAccess") != "Y":
            return None
        url_list = record.get("fullTextUrlList")
        urls = url_list.get("fullTextUrl") if isinstance(url_list, dict) else None
        if not isinstance(urls, list):
            return None
        for entry in urls:
            if (
                isinstance(entry, dict)
                and entry.get("documentStyle") == "pdf"
                and entry.get("site") == "Europe_PMC"
                and isinstance(entry.get("url"), str)
                and entry["url"]
            ):
                return PdfCandidate(url=entry["url"], source=SourceName.PUBMED)
        return None

    # --- ECitMatch + the esummary record check (R3, citation keys) -----------------------

    async def ecitmatch(self, citations: Sequence[EcitMatchCitation]) -> dict[str, str | None]:
        """Match citations to PubMed records through NCBI **ECitMatch**
        (``GET ecitmatch.cgi?db=pubmed&retmode=xml&bdata=<lines>``), in batches of
        :data:`ECITMATCH_BATCH` lines. Returns ``{key: pmid | None}`` in the input's keys —
        ``None`` for every miss (``NOT_FOUND``, ``AMBIGUOUS``, ``INVALID_JOURNAL``).

        Goes through the shared HTTP layer (rate limit — 3 req/s without an NCBI key, 10 with
        one — response cache, retries, circuit breaker)."""
        out: dict[str, str | None] = {}
        for start in range(0, len(citations), ECITMATCH_BATCH):
            batch = citations[start : start + ECITMATCH_BATCH]
            keys = {citation.key for citation in batch}
            response = await self._http.request(
                "GET",
                f"{self._base_url}/ecitmatch.cgi",
                params=self._params(
                    {
                        "db": "pubmed",
                        "retmode": "xml",
                        "bdata": "\n".join(citation.bdata_line() for citation in batch),
                    }
                ),
            )
            if not 200 <= response.status_code < 300:
                raise SourceError(SourceName.PUBMED, f"ecitmatch -> HTTP {response.status_code}")
            out.update(_parse_ecitmatch(response.text, keys))
        return out

    def _record_to_candidate(self, record: dict[str, Any], pmid: str) -> CitationCandidate:
        """One esummary record as a :class:`~paperz.references.citation_match.CitationCandidate`
        for the acceptance rule: authors (surnames in order), year from the pubdate, volume,
        first page of the page range, and the journal with its ISO abbreviation and full name."""
        ids = _article_ids(record)
        if not ids.pmid:
            ids = ids.model_copy(update={"pmid": pmid})
        authors = [
            entry["name"]
            for entry in record.get("authors") or []
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        ]
        pubdate = record.get("pubdate")
        containers = [
            value
            for value in (
                record.get("source") if isinstance(record.get("source"), str) else None,
                record.get("fulljournalname")
                if isinstance(record.get("fulljournalname"), str)
                else None,
            )
            if value
        ]
        title = record.get("title")
        pages = record.get("pages")
        return CitationCandidate(
            source=SourceName.PUBMED.value,
            doi=ids.doi,
            pmid=ids.pmid,
            title=title if isinstance(title, str) else None,
            year=_year_from_pubdate(pubdate) if isinstance(pubdate, str) else None,
            surnames=tuple(_pubmed_surname(name) for name in authors),
            volume=record.get("volume") if isinstance(record.get("volume"), str) else None,
            first_page=first_page_of(pages) if isinstance(pages, str) else None,
            containers=tuple(containers),
        )

    async def citation_records(self, pmids: Sequence[str]) -> list[CitationCandidate]:
        """Check found PMIDs through **one esummary batch** per :data:`ESUMMARY_BATCH` ids
        (``esummary.fcgi?db=pubmed&id=<comma list>``), so the citation-key acceptance rule runs
        on PubMed's own record. Returns the candidates in the input's order; unknown PMIDs are
        skipped."""
        out: list[CitationCandidate] = []
        for start in range(0, len(pmids), ESUMMARY_BATCH):
            batch = [pmid for pmid in pmids[start : start + ESUMMARY_BATCH] if pmid]
            if not batch:
                continue
            summary = await self._http.request_json(
                "GET",
                f"{self._base_url}/esummary.fcgi",
                params=self._params({"db": "pubmed", "id": ",".join(batch)}),
            )
            result = summary.get("result") if isinstance(summary, dict) else None
            uids = result.get("uids") if isinstance(result, dict) else None
            if not isinstance(uids, list):
                raise SourceError(SourceName.PUBMED, "esummary: malformed response")
            by_uid: dict[str, dict[str, Any]] = {}
            for uid in uids:
                record = result.get(str(uid)) if isinstance(result, dict) else None
                if isinstance(record, dict):
                    by_uid[str(uid)] = record
            for pmid in batch:
                record = by_uid.get(pmid)
                if record is not None:
                    out.append(self._record_to_candidate(record, pmid))
        return out
