/**
 * The one-line previews of the paper page's disclosure rows (A3, slides 04, 05): what each
 * collapsed row says about its content, computed from the paper detail alone
 * (`reference_counts`, `cited_by_count`, `note_preview`, `annotation_count`), so nothing has to load
 * before a row is opened. Pure functions, kept out of the component files.
 */

import type { AnnotationOut } from "@/components/annotations/use-annotations";
import {
  ANALYSIS_SUBSTEP_OBJECTS,
  runningStepLabel,
  staleOutputs,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import { parseSummaryValue } from "@/components/papers/summary-fields";
import type { PaperDetail, PaperStatus, SummaryOut } from "@/components/papers/use-papers";
import { hasStoredPdf } from "@/components/reader/pdf-source";

/** "1 field" / "8 fields". */
export function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** [1, 2, 6] → "1, 2 and 6". */
export function joinList(items: readonly (string | number)[]): string {
  const words = items.map(String);
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

/** "5 Dec" (this year) or "5 Dec 2025". */
function formatShortDate(iso: string | null | undefined): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    ...(date.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }),
  });
}

/** "5 Dec 2026, 09:41". */
export function formatLongDate(iso: string | null | undefined): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Why Read is unavailable (no stored PDF), by the paper's PDF status; null when it can be read. */
export function readUnavailableReason(paper: PaperDetail): string | null {
  if (hasStoredPdf(paper)) return null;
  switch (paper.pdf_status) {
    case "searching":
      return "Looking for a PDF; Read becomes available once one is found";
    case "not_found":
      return "No PDF found. Upload one from More (…)";
    default:
      return "No PDF stored yet. Upload one from More (…)";
  }
}

// --- Reading ------------------------------------------------------------------------------

/** Summary row: the key idea (or the first prose field) as the preview, and "8 fields · 3 contributions". */
export function summaryPreview(summary: SummaryOut | null | undefined): {
  preview: string | null;
  meta: string | null;
} {
  if (summary == null) return { preview: null, meta: null };
  const fields = summary.fields ?? [];
  const prose = (key?: string): string | null => {
    for (const field of fields) {
      if (key !== undefined && field.key !== key) continue;
      const value = parseSummaryValue(field);
      if (value.kind === "text") return value.text;
    }
    return null;
  };
  const contributions = summary.contributions?.length ?? 0;
  const meta = [
    fields.length > 0 ? plural(fields.length, "field") : null,
    contributions > 0 ? plural(contributions, "contribution") : null,
  ]
    .filter((part): part is string => part !== null)
    .join(" · ");
  return {
    preview: prose("key_idea") ?? prose() ?? summary.contributions?.[0] ?? null,
    meta: meta === "" ? null : meta,
  };
}

type ReferenceCounts = NonNullable<PaperDetail["reference_counts"]>;

/** References row: "59 in library · 4 references · 2 web · 4 unresolved" — zero parts omitted;
 * while the background search runs, "N unresolved (looking up M)". */
export function referencesPreview(counts: ReferenceCounts | null | undefined): string {
  const total = counts?.total ?? 0;
  if (total === 0) return "No references recorded yet";
  const inLibrary = counts?.in_library ?? 0;
  const outside = Math.max(0, (counts?.linked ?? 0) - inLibrary);
  const web = counts?.web ?? 0;
  const unresolved = counts?.unresolved ?? 0;
  const searching = counts?.searching ?? 0;
  const parts = [
    inLibrary > 0 ? `${inLibrary} in library` : null,
    outside > 0 ? `${outside} ${outside === 1 ? "reference" : "references"}` : null,
    web > 0 ? `${web} web` : null,
    unresolved > 0
      ? searching > 0
        ? `${unresolved} unresolved (looking up ${searching})`
        : `${unresolved} unresolved`
      : null,
  ]
    .filter((part): part is string => part !== null)
    .join(" · ");
  return parts === "" ? plural(total, "reference") : parts;
}

/** Cited-by row. */
export function citedByPreview(count: number): string {
  return count === 0 ? "No paper in this library cites it yet" : "Papers in this library that cite it";
}

// --- Yours --------------------------------------------------------------------------------

/** Annotations row: "5 highlights, 2 notes · pages 1, 2 and 6". */
export function annotationsPreview(annotations: readonly AnnotationOut[]): string {
  if (annotations.length === 0) return "No annotations yet";
  const notes = annotations.filter((annotation) => (annotation.note_md ?? "").trim() !== "").length;
  const highlights = annotations.length - notes;
  const pages = [...new Set(annotations.map((annotation) => annotation.page))].sort((a, b) => a - b);
  const kinds = [
    highlights > 0 ? plural(highlights, "highlight") : null,
    notes > 0 ? plural(notes, "note") : null,
  ]
    .filter((part): part is string => part !== null)
    .join(", ");
  return `${kinds} · ${pages.length === 1 ? "page" : "pages"} ${joinList(pages)}`;
}

/** Annotations row with none: why, and what to do. */
export function emptyAnnotationsPreview(paper: PaperDetail): string {
  return hasStoredPdf(paper) ? "None yet · select text in the reader to highlight it" : "None yet · needs a PDF";
}

// --- Record -------------------------------------------------------------------------------

/** Links & files row: "PDF · arXiv · Semantic Scholar · 2 code repositories". */
export function linksPreview(paper: PaperDetail): string {
  const artifacts = paper.artifacts ?? [];
  const count = (kind: string) => artifacts.filter((artifact) => artifact.kind === kind).length;
  const ids = paper.ids;
  const has = (value: string | null | undefined) => value != null && value !== "";
  const code = count("code");
  const datasets = count("dataset");
  const supplementary = count("supplementary");
  const parts = [
    hasStoredPdf(paper) ? "PDF" : count("pdf") > 0 ? "PDF link" : null,
    has(ids.arxiv_id) ? "arXiv" : null,
    has(ids.doi) ? "DOI" : null,
    has(ids.pmid) || has(ids.pmcid) ? "PubMed" : null,
    has(ids.s2_id) ? "Semantic Scholar" : null,
    code > 0 ? (code === 1 ? "code repository" : `${code} code repositories`) : null,
    datasets > 0 ? plural(datasets, "dataset") : null,
    supplementary > 0 ? "supplementary material" : null,
  ].filter((part): part is string => part !== null);
  return parts.length === 0 ? "No links or files yet" : parts.join(" · ");
}

/** Details row: identifiers after the citation key, then the origin. */
export function detailsPreview(paper: PaperDetail): string {
  const ids = paper.ids;
  const parts = [
    ids.arxiv_id != null && ids.arxiv_id !== "" ? `arXiv ${ids.arxiv_id}` : null,
    ids.doi != null && ids.doi !== "" ? `DOI ${ids.doi}` : null,
    paper.in_library
      ? `In your library, added ${formatShortDate(paper.created_at)}`
      : "Reference",
  ].filter((part): part is string => part !== null);
  return parts.join(" · ");
}

/** Analysis row: "Method · confidence 100% · LLM", or the analysis state when there is no type. */
export function analysisPreview(paper: PaperDetail): string {
  const classification = paper.classification;
  if (classification == null) {
    switch (paper.analysis_status) {
      case "running":
        return "Analyzing now";
      case "failed":
        return "The last analysis failed";
      default:
        return "Not analyzed yet";
    }
  }
  const name = classification.primary.name ?? classification.primary.key;
  return [
    name.split(" / ")[0] ?? name,
    `confidence ${Math.round(classification.confidence * 100)}%`,
    classification.source === "human" ? "set by you" : "LLM",
  ].join(" · ");
}

/** Analysis row's count: "1 of 7 out of date" or "All outputs current" (null when unknown). */
export function analysisOutputsMeta(outputs: AnalysisOutputOut[] | null | undefined): {
  text: string;
  stale: boolean;
} | null {
  const all = outputs ?? [];
  if (all.length === 0) return null;
  const stale = staleOutputs(all).length;
  return stale === 0
    ? { text: "All outputs current", stale: false }
    : { text: `${stale} of ${all.length} out of date`, stale: true };
}

const PAPER_STATUS_WORDS: Record<PaperStatus, string> = {
  queued: "Queued",
  resolving: "Resolving metadata",
  pdf_search: "Searching for a PDF",
  needs_pdf: "Needs a PDF",
  parsing: "Parsing",
  analyzing: "Analyzing",
  fetching_references: "Fetching references",
  unprocessed: "Not processed",
  ready: "Ready",
  failed: "Failed",
};

export function paperStatusWord(status: PaperStatus): string {
  return PAPER_STATUS_WORDS[status] ?? status;
}

/** Processing row: "Ready · nothing queued", "Queued · position 3", "Analyzing · summary". */
export function processingPreview(paper: PaperDetail, substep: string | null = null): string {
  const queue = paper.queue;
  if (queue == null) return `${paperStatusWord(paper.status)} · nothing queued`;
  switch (queue.state) {
    case "queued":
      return queue.position != null ? `Queued · position ${queue.position}` : "Queued";
    case "running": {
      const object =
        queue.current_step === "analyze" && substep != null ? ANALYSIS_SUBSTEP_OBJECTS[substep] : undefined;
      return [runningStepLabel(queue.current_step), object].filter(Boolean).join(" · ");
    }
    case "parked":
      return "Waiting for a PDF";
    case "failed":
      return `Failed · ${queue.last_error ?? "unknown error"}`;
    default:
      return paperStatusWord(paper.status);
  }
}
