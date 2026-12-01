/**
 * Library filter state (UI level), its conversion to the `GET /api/v1/papers` query parameters,
 * and its round-trip through the URL search params (`/library?status=ready&pool_id=…&…`).
 * Kept separate from the filter components so those only export components.
 *
 * Sprint 2 (T23): the paper-type filter was applied client-side over the loaded pages.
 * Sprint 3 (T36): the `type`, `pool_id` and `label_id` filters are sent to the API (T30
 * contract, implemented by T33) — only the "Not classified" (`unanalyzed`) type value stays
 * client-side, because the API's `type` parameter takes a type key.
 */

import type { LibraryFilters, PaperListItem, PaperStatus } from "@/components/papers/use-papers";

export type SeedFilter = "all" | "seed" | "explored";

/** The type filter's special values; anything else is a paper-type key. */
export const TYPE_FILTER_ALL = "all";
export const TYPE_FILTER_UNANALYZED = "unanalyzed";

/** The pool/label filter's "no filter" value. */
export const LABEL_FILTER_ALL = "all";

export interface LibraryFilterState {
  q: string;
  status: PaperStatus | "all";
  needsPdf: boolean;
  seed: SeedFilter;
  /** Paper-type key, "unanalyzed", or "all". Sent server-side as `type` when it is a key. */
  type: string;
  /** Pool id, or "all"; sent server-side as `pool_id`. */
  poolId: string;
  /** Label id within the selected pool, or "all"; sent server-side as `label_id`. */
  labelId: string;
  yearFrom: string;
  yearTo: string;
  /** "Show unexplored references": also list the beyond-max-depth stubs (T26). */
  showUnexplored: boolean;
}

export const INITIAL_FILTERS: LibraryFilterState = {
  q: "",
  status: "all",
  needsPdf: false,
  seed: "all",
  type: TYPE_FILTER_ALL,
  poolId: LABEL_FILTER_ALL,
  labelId: LABEL_FILTER_ALL,
  yearFrom: "",
  yearTo: "",
  showUnexplored: false,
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

/**
 * The `GET /api/v1/papers` query parameters the library sends. Extends the shared
 * `LibraryFilters` with the unexplored-stubs toggle (T26): by default the API hides the
 * papers beyond the current max depth that were never processed; `show_unexplored=true`
 * includes them.
 */
export interface LibraryQueryFilters extends LibraryFilters {
  show_unexplored?: boolean;
}

/** UI filter state → API query parameters. The needs-PDF toggle forces `status=needs_pdf`.
 * Sprint 3 (T36): `type` (when a real key), `pool_id` and `label_id` go server-side. */
export function toLibraryFilters(state: LibraryFilterState): LibraryQueryFilters {
  const q = state.q.trim();
  return {
    q: q === "" ? undefined : q,
    status: state.needsPdf ? "needs_pdf" : state.status === "all" ? undefined : state.status,
    is_seed: state.seed === "all" ? undefined : state.seed === "seed",
    type:
      state.type === TYPE_FILTER_ALL || state.type === TYPE_FILTER_UNANALYZED
        ? undefined
        : state.type,
    pool_id: state.poolId === LABEL_FILTER_ALL ? undefined : state.poolId,
    label_id: state.labelId === LABEL_FILTER_ALL ? undefined : state.labelId,
    year_from: parseYear(state.yearFrom),
    year_to: parseYear(state.yearTo),
    show_unexplored: state.showUnexplored ? true : undefined,
  };
}

/**
 * Whether a library row matches the type filter when it cannot be sent to the API — only the
 * "Not classified" (`unanalyzed`) value is filtered client-side now (T36); real type keys are
 * filtered server-side via the `type` parameter.
 */
export function matchesTypeFilter(paper: PaperListItem, filter: string): boolean {
  if (filter === TYPE_FILTER_ALL || filter !== TYPE_FILTER_UNANALYZED) return true;
  return paper.primary_type == null;
}

// --- URL round-trip ---------------------------------------------------------------
//
// The library route has no `validateSearch` in the frozen route table, so the search params
// are read loosely (`useSearch({ strict: false })`) and written through `navigate`; only
// non-default values are serialized, so `/library` stays clean.

const SEARCH_KEYS = {
  q: "q",
  status: "status",
  needsPdf: "needs_pdf",
  seed: "seed",
  type: "type",
  poolId: "pool_id",
  labelId: "label_id",
  yearFrom: "year_from",
  yearTo: "year_to",
  showUnexplored: "show_unexplored",
} as const;

function nonEmptyString(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

/** UI filter state → URL search params (defaults omitted). */
export function filtersToSearch(state: LibraryFilterState): Record<string, string> {
  const search: Record<string, string> = {};
  const q = state.q.trim();
  if (q !== "") search[SEARCH_KEYS.q] = q;
  if (state.status !== "all") search[SEARCH_KEYS.status] = state.status;
  if (state.needsPdf) search[SEARCH_KEYS.needsPdf] = "true";
  if (state.seed !== "all") search[SEARCH_KEYS.seed] = state.seed;
  if (state.type !== TYPE_FILTER_ALL) search[SEARCH_KEYS.type] = state.type;
  if (state.poolId !== LABEL_FILTER_ALL) search[SEARCH_KEYS.poolId] = state.poolId;
  if (state.labelId !== LABEL_FILTER_ALL) search[SEARCH_KEYS.labelId] = state.labelId;
  if (state.yearFrom.trim() !== "") search[SEARCH_KEYS.yearFrom] = state.yearFrom.trim();
  if (state.yearTo.trim() !== "") search[SEARCH_KEYS.yearTo] = state.yearTo.trim();
  if (state.showUnexplored) search[SEARCH_KEYS.showUnexplored] = "true";
  return search;
}

/** URL search params → UI filter state (merged over the initial state; unknown values fall back). */
export function searchToFilters(search: Record<string, unknown>): LibraryFilterState {
  const state = { ...INITIAL_FILTERS };
  const q = nonEmptyString(search[SEARCH_KEYS.q]);
  if (q !== undefined) state.q = q;
  const status = nonEmptyString(search[SEARCH_KEYS.status]);
  if (status !== undefined && (status === "all" || STATUS_OPTIONS.includes(status as PaperStatus)))
    state.status = status as PaperStatus | "all";
  if (search[SEARCH_KEYS.needsPdf] === true || search[SEARCH_KEYS.needsPdf] === "true")
    state.needsPdf = true;
  const seed = nonEmptyString(search[SEARCH_KEYS.seed]);
  if (seed === "all" || seed === "seed" || seed === "explored") state.seed = seed;
  const type = nonEmptyString(search[SEARCH_KEYS.type]);
  if (type !== undefined) state.type = type;
  const poolId = nonEmptyString(search[SEARCH_KEYS.poolId]);
  if (poolId !== undefined) state.poolId = poolId;
  const labelId = nonEmptyString(search[SEARCH_KEYS.labelId]);
  if (labelId !== undefined) state.labelId = labelId;
  const yearFrom = nonEmptyString(search[SEARCH_KEYS.yearFrom]);
  if (yearFrom !== undefined) state.yearFrom = yearFrom;
  const yearTo = nonEmptyString(search[SEARCH_KEYS.yearTo]);
  if (yearTo !== undefined) state.yearTo = yearTo;
  if (search[SEARCH_KEYS.showUnexplored] === true || search[SEARCH_KEYS.showUnexplored] === "true")
    state.showUnexplored = true;
  return state;
}
