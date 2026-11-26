/**
 * Library filter state (UI level) and its conversion to the `GET /api/v1/papers` query
 * parameters. Kept separate from the filter components so those only export components.
 */

import type { LibraryFilters, PaperStatus } from "@/components/papers/use-papers";

export type SeedFilter = "all" | "seed" | "explored";

export interface LibraryFilterState {
  q: string;
  status: PaperStatus | "all";
  needsPdf: boolean;
  seed: SeedFilter;
  yearFrom: string;
  yearTo: string;
}

export const INITIAL_FILTERS: LibraryFilterState = {
  q: "",
  status: "all",
  needsPdf: false,
  seed: "all",
  yearFrom: "",
  yearTo: "",
};

const STATUS_OPTIONS: PaperStatus[] = [
  "queued",
  "resolving",
  "pdf_search",
  "needs_pdf",
  "parsing",
  "analyzing",
  "exploring",
  "ready",
  "failed",
];

export const STATUS_OPTIONS_LIST: readonly PaperStatus[] = STATUS_OPTIONS;

export const STATUS_LABELS: Record<PaperStatus, string> = {
  queued: "Queued",
  resolving: "Resolving",
  pdf_search: "PDF search",
  needs_pdf: "Needs PDF",
  parsing: "Parsing",
  analyzing: "Analyzing",
  exploring: "Exploring",
  ready: "Ready",
  failed: "Failed",
};

function parseYear(value: string): number | undefined {
  const trimmed = value.trim();
  if (trimmed === "") return undefined;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isNaN(parsed) ? undefined : parsed;
}

/** UI filter state → API query parameters. The needs-PDF toggle forces `status=needs_pdf`. */
export function toLibraryFilters(state: LibraryFilterState): LibraryFilters {
  const q = state.q.trim();
  return {
    q: q === "" ? undefined : q,
    status: state.needsPdf ? "needs_pdf" : state.status === "all" ? undefined : state.status,
    is_seed: state.seed === "all" ? undefined : state.seed === "seed",
    year_from: parseYear(state.yearFrom),
    year_to: parseYear(state.yearTo),
  };
}
