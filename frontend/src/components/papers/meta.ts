/**
 * Pure helpers for paper metadata display: source labels (design §13.1), external-id and
 * artifact links. Kept out of the component files so those only export components.
 */

import type { ArtifactOut, ExternalIds, SourceName } from "@/components/papers/use-papers";

/** Display names for `SourceName` values, used by field hints and artifact labels. */
const SOURCE_LABELS: Record<SourceName, string> = {
  s2: "Semantic Scholar",
  crossref: "Crossref",
  arxiv: "arXiv",
  biorxiv: "bioRxiv",
  pubmed: "PubMed",
  unpaywall: "Unpaywall",
  datacite: "DataCite",
  upload: "Uploaded by a user",
  extension: "Browser extension",
  regex_extracted: "Extracted from text",
  llm_extracted: "LLM extraction",
  human: "Entered manually",
  landing_page: "The paper's page",
};

/** Link to the Semantic Scholar paper page for an S2 paper id (design §13.1). */
export function s2PaperUrl(s2Id: string): string {
  return `https://www.semanticscholar.org/paper/${s2Id}`;
}

/** Label for a source, or `null` when there is none. */
export function sourceLabel(source: SourceName | null | undefined): string | null {
  if (source == null) return null;
  return SOURCE_LABELS[source] ?? source;
}

export interface ExternalIdLink {
  label: string;
  url: string;
}

/** All external links for a paper's identifiers, in a stable order. */
export function externalIdLinks(ids: ExternalIds): ExternalIdLink[] {
  const links: ExternalIdLink[] = [];
  if (ids.doi != null && ids.doi !== "")
    links.push({ label: `doi:${ids.doi}`, url: `https://doi.org/${ids.doi}` });
  if (ids.arxiv_id != null && ids.arxiv_id !== "")
    links.push({ label: `arXiv:${ids.arxiv_id}`, url: `https://arxiv.org/abs/${ids.arxiv_id}` });
  if (ids.pmid != null && ids.pmid !== "")
    links.push({ label: `PMID ${ids.pmid}`, url: `https://pubmed.ncbi.nlm.nih.gov/${ids.pmid}/` });
  if (ids.pmcid != null && ids.pmcid !== "")
    links.push({
      label: ids.pmcid,
      url: `https://www.ncbi.nlm.nih.gov/pmc/articles/${ids.pmcid}/`,
    });
  if (ids.s2_id != null && ids.s2_id !== "")
    links.push({ label: "Semantic Scholar", url: s2PaperUrl(ids.s2_id) });
  return links;
}

/** Where an artifact can be opened: its external URL, or the files route for stored blobs. */
export function artifactHref(artifact: ArtifactOut): string | null {
  if (artifact.url != null && artifact.url !== "") return artifact.url;
  if (artifact.storage_key != null && artifact.storage_key !== "")
    return `/api/v1/files/${artifact.id}`;
  return null;
}

/** Human label for an artifact row. */
export function artifactLabel(artifact: ArtifactOut): string {
  if (artifact.label != null && artifact.label !== "") return artifact.label;
  switch (artifact.kind) {
    case "landing_url":
      return "Landing page";
    case "pdf":
      return "PDF";
    case "dataset":
      return "Dataset";
    case "code":
      return "Code";
    case "supplementary":
      return "Supplementary material";
    default:
      return "Other artifact";
  }
}

/**
 * The reference page's external links, in a stable order: DOI, arXiv, Semantic Scholar, and
 * the open-access PDF URL when one is known (a `pdf` artifact with an external URL).
 */
export function referenceLinks(paper: {
  ids: ExternalIds;
  artifacts?: ArtifactOut[] | null;
}): ExternalIdLink[] {
  const links: ExternalIdLink[] = [];
  const { doi, arxiv_id, s2_id } = paper.ids;
  if (doi != null && doi !== "") links.push({ label: "DOI", url: `https://doi.org/${doi}` });
  if (arxiv_id != null && arxiv_id !== "")
    links.push({ label: "arXiv", url: `https://arxiv.org/abs/${arxiv_id}` });
  if (s2_id != null && s2_id !== "") links.push({ label: "Semantic Scholar", url: s2PaperUrl(s2_id) });
  const pdf = (paper.artifacts ?? []).find((artifact) => artifact.kind === "pdf" && artifact.url != null && artifact.url !== "");
  if (pdf !== undefined && pdf.url != null) links.push({ label: "Open PDF", url: pdf.url });
  return links;
}
