/**
 * Library filter state (UI level), its conversion to the `GET /api/v1/papers` query parameters,
 * and its round-trip through the URL search params (`/library?label_id=…&type=…`).
 * Kept separate from the filter components so those only export components.
 *
 * Sprint 2 (T23): the paper-type filter was applied client-side over the loaded pages.
 * Sprint 3 (T36): the `type` and `label_id` filters are sent to the API (T30 contract,
 * implemented by T33) — only the "Not classified" (`unanalyzed`) type value stays client-side,
 * because the API's `type` parameter takes a type key.
 * R4 (follow-up round): the Status select, the "Needs PDF only" and "Show unexplored
 * references" checkboxes and the Pool select are gone. The Label filter is one combobox over
 * the labels of every active pool. The old URL params (`status`, `needs_pdf`,
 * `show_unexplored`, `pool_id`) are ignored when present. The search box is the free-form
 * `q` (title, author, year, label) sent as-is.
 */

import type { LibraryFilters, PaperListItem, PaperStatus } from "@/components/papers/use-papers";

export type SeedFilter = "all" | "seed" | "explored";

/** The type filter's special values; anything else is a paper-type key. */
export const TYPE_FILTER_ALL = "all";
export const TYPE_FILTER_UNANALYZED = "unanalyzed";

/** The label filter's "no filter" value. */
export const LABEL_FILTER_ALL = "all";

/**
 * Human-readable status labels. R4: the Library view no longer has a Status select, but the
 * search page's status filter (`components/search/search-filters.tsx`) reuses this map.
 */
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

export interface LibraryFilterState {
  q: string;
  seed: SeedFilter;
  /** Paper-type key, "unanalyzed", or "all". Sent server-side as `type` when it is a key. */
  type: string;
  /** Label id (any active pool), or "all"; sent server-side as `label_id`. */
  labelId: string;
  yearFrom: string;
  yearTo: string;
}

export const INITIAL_FILTERS: LibraryFilterState = {
  q: "",
  seed: "all",
  type: TYPE_FILTER_ALL,
  labelId: LABEL_FILTER_ALL,
  yearFrom: "",
  yearTo: "",
};

function parseYear(value: string): number | undefined {
  const trimmed = value.trim();
  if (trimmed === "") return undefined;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isNaN(parsed) ? undefined : parsed;
}

/**
 * The `GET /api/v1/papers` query parameters the library sends. R4: the API's default scope is
 * resolved papers only (the resolve step completed at least once), so no scope parameter is
 * sent; `status` / `pdf_status` / `show_unexplored` / `pool_id` stay available for other
 * callers (the Needs-PDF page uses `status=needs_pdf`) but the Library view does not use them.
 */
export type LibraryQueryFilters = LibraryFilters;

/** UI filter state → API query parameters. */
export function toLibraryFilters(state: LibraryFilterState): LibraryQueryFilters {
  const q = state.q.trim();
  return {
    q: q === "" ? undefined : q,
    is_seed: state.seed === "all" ? undefined : state.seed === "seed",
    type:
      state.type === TYPE_FILTER_ALL || state.type === TYPE_FILTER_UNANALYZED
        ? undefined
        : state.type,
    label_id: state.labelId === LABEL_FILTER_ALL ? undefined : state.labelId,
    year_from: parseYear(state.yearFrom),
    year_to: parseYear(state.yearTo),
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
// non-default values are serialized, so `/library` stays clean. R4: the removed controls'
// params (`status`, `needs_pdf`, `show_unexplored`, `pool_id`) are deliberately not read.

const SEARCH_KEYS = {
  q: "q",
  seed: "seed",
  type: "type",
  labelId: "label_id",
  yearFrom: "year_from",
  yearTo: "year_to",
} as const;

function nonEmptyString(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

/** UI filter state → URL search params (defaults omitted). */
export function filtersToSearch(state: LibraryFilterState): Record<string, string> {
  const search: Record<string, string> = {};
  const q = state.q.trim();
  if (q !== "") search[SEARCH_KEYS.q] = q;
  if (state.seed !== "all") search[SEARCH_KEYS.seed] = state.seed;
  if (state.type !== TYPE_FILTER_ALL) search[SEARCH_KEYS.type] = state.type;
  if (state.labelId !== LABEL_FILTER_ALL) search[SEARCH_KEYS.labelId] = state.labelId;
  if (state.yearFrom.trim() !== "") search[SEARCH_KEYS.yearFrom] = state.yearFrom.trim();
  if (state.yearTo.trim() !== "") search[SEARCH_KEYS.yearTo] = state.yearTo.trim();
  return search;
}

/** URL search params → UI filter state (merged over the initial state; unknown values fall
 * back, and the removed controls' params are ignored). */
export function searchToFilters(search: Record<string, unknown>): LibraryFilterState {
  const state = { ...INITIAL_FILTERS };
  const q = nonEmptyString(search[SEARCH_KEYS.q]);
  if (q !== undefined) state.q = q;
  const seed = nonEmptyString(search[SEARCH_KEYS.seed]);
  if (seed === "all" || seed === "seed" || seed === "explored") state.seed = seed;
  const type = nonEmptyString(search[SEARCH_KEYS.type]);
  if (type !== undefined) state.type = type;
  const labelId = nonEmptyString(search[SEARCH_KEYS.labelId]);
  if (labelId !== undefined) state.labelId = labelId;
  const yearFrom = nonEmptyString(search[SEARCH_KEYS.yearFrom]);
  if (yearFrom !== undefined) state.yearFrom = yearFrom;
  const yearTo = nonEmptyString(search[SEARCH_KEYS.yearTo]);
  if (yearTo !== undefined) state.yearTo = yearTo;
  return state;
}
