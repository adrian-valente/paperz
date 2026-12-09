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
 * Sprint 5 (U2, Reading Room): the filters are pills (Type, Label, Origin, Year) over the same
 * URL params; the view helpers below name the page ("All papers", "Seeds", a label…) and tell
 * which preset count of `GET /papers/counts` applies. The year range only accepts the years the
 * API validates (1000–3000), so a half-typed year never reaches it. The sort vocabulary lists
 * the orders `GET /papers` supports.
 * Follow-up F1: the library shows **seeds by default**, everywhere (label views, the free-form
 * filter, type and year): no `seed` param = seeds, `seed=explored`, `seed=all`. The old
 * `seed=seed` URLs still read as seeds (the page rewrites them to no param).
 * Follow-up S1: the API sorts (`sort`: recently added, year either way, title, first author)
 * with a keyset cursor, so every order pages correctly; `sort` is in the URL (the default
 * omitted) and each order names the headings the reading list groups its rows under.
 */

import type { components } from "@/api/schema";
import type { LibraryFilters, PaperListItem, PaperStatus } from "@/components/papers/use-papers";
import type { LibraryCounts } from "@/lib/use-library-counts";
import type { ReadingListGrouping } from "@/routes/library/reading-list-entries";

/** The Origin filter: seeds (the default), explored papers, or every library paper. */
export type SeedFilter = "seed" | "explored" | "all";

/** F1: the library's default origin, everywhere — what `/library` with no `seed` param lists. */
export const DEFAULT_SEED: SeedFilter = "seed";

/** The Origin pill's words for each value. */
export const ORIGIN_LABELS: Record<SeedFilter, string> = {
  seed: "Seeds",
  explored: "Explored",
  all: "All papers",
};

/** The type filter's special values; anything else is a paper-type key. */
export const TYPE_FILTER_ALL = "all";
export const TYPE_FILTER_UNANALYZED = "unanalyzed";

/** The label filter's "no filter" value. */
export const LABEL_FILTER_ALL = "all";

/** The year range the API accepts (`year_from` / `year_to`, 1000–3000). */
export const YEAR_MIN = 1000;
export const YEAR_MAX = 3000;

/**
 * The list orders of `GET /api/v1/papers` (`sort`, follow-up S1), sorted server-side over the
 * whole library: a cursor-paginated list cannot be sorted on the client. Each order groups the
 * reading list its own way (`grouping`): by the day added, the year, or the first letter of the
 * title or of the first author's family name.
 */
export type LibrarySort = components["schemas"]["PaperListSort"];

export interface LibrarySortOption {
  value: LibrarySort;
  label: string;
  description: string;
  grouping: ReadingListGrouping;
}

export const LIBRARY_SORTS: readonly LibrarySortOption[] = [
  { value: "recent", label: "Recently added", description: "Newest first, grouped by day added", grouping: "day" },
  { value: "year_desc", label: "Year (newest first)", description: "Latest first, grouped by year", grouping: "year" },
  { value: "year_asc", label: "Year (oldest first)", description: "Earliest first, grouped by year", grouping: "year" },
  { value: "title", label: "Title (A–Z)", description: "Alphabetical, grouped by letter", grouping: "title" },
  { value: "author", label: "First author (A–Z)", description: "By family name, then title", grouping: "author" },
];

export const DEFAULT_SORT: LibrarySort = "recent";

/** The reading list's headings under an order. */
export function sortGrouping(sort: LibrarySort): ReadingListGrouping {
  return LIBRARY_SORTS.find((option) => option.value === sort)?.grouping ?? "none";
}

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
  sort: LibrarySort;
}

export const INITIAL_FILTERS: LibraryFilterState = {
  q: "",
  seed: DEFAULT_SEED,
  type: TYPE_FILTER_ALL,
  labelId: LABEL_FILTER_ALL,
  yearFrom: "",
  yearTo: "",
  sort: DEFAULT_SORT,
};

/** A year the API accepts, or undefined (empty, not a whole number, out of range). */
export function parseYear(value: string): number | undefined {
  const trimmed = value.trim();
  if (!/^\d{4}$/.test(trimmed)) return undefined;
  const parsed = Number.parseInt(trimmed, 10);
  return parsed >= YEAR_MIN && parsed <= YEAR_MAX ? parsed : undefined;
}

/**
 * The `GET /api/v1/papers` query parameters the library sends. R4: the API's default scope is
 * resolved papers only (the resolve step completed at least once), so no scope parameter is
 * sent; `status` / `pdf_status` / `show_unexplored` / `pool_id` stay available for other
 * callers (the Needs-PDF page uses `status=needs_pdf`) but the Library view does not use them.
 * S1: plus `sort` (omitted for the default); `usePaperList` sends every field it is given.
 */
export type LibraryQueryFilters = LibraryFilters & { sort?: LibrarySort };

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
    sort: state.sort === DEFAULT_SORT ? undefined : state.sort,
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

/** Whether a filter other than the origin (text, Type, Label, Year) narrows the list. */
export function hasNarrowingFilters(state: LibraryFilterState): boolean {
  return (
    state.q.trim() !== "" ||
    state.type !== TYPE_FILTER_ALL ||
    state.labelId !== LABEL_FILTER_ALL ||
    parseYear(state.yearFrom) !== undefined ||
    parseYear(state.yearTo) !== undefined
  );
}

/** Whether any filter differs from the default view (the seeds, unfiltered). */
export function hasActiveFilters(state: LibraryFilterState): boolean {
  return state.seed !== DEFAULT_SEED || hasNarrowingFilters(state);
}

/** The filters cleared (back to the seeds), keeping the sort. */
export function clearFilters(state: LibraryFilterState): LibraryFilterState {
  return { ...INITIAL_FILTERS, sort: state.sort };
}

/** "2016–2024", "2016 and later", "Until 2024", or null when no valid bound is set. */
export function yearRangeLabel(yearFrom: string, yearTo: string): string | null {
  const from = parseYear(yearFrom);
  const to = parseYear(yearTo);
  if (from !== undefined && to !== undefined) return from === to ? String(from) : `${from}–${to}`;
  if (from !== undefined) return `${from} and later`;
  if (to !== undefined) return `Until ${to}`;
  return null;
}

// --- the view: page title and its preset count -------------------------------------------

/** Which `LibraryCounts` field counts the current view, when one does. A label's count follows
 * the origin (F1): its seeds (`label_seeds`), all its papers (`labels`), or the difference. */
export type LibraryPresetCount =
  | { kind: "all" }
  | { kind: "seeds" }
  | { kind: "explored" }
  | { kind: "label"; labelId: string; origin: SeedFilter };

export interface LibraryView {
  /** What the page is named after: the label when filtered by one, else the origin preset. */
  kind: "all" | "seeds" | "explored" | "label";
  /** The preset count that equals this view's total, or null when other filters narrow it. */
  presetCount: LibraryPresetCount | null;
}

const ORIGIN_VIEWS = { seed: "seeds", explored: "explored", all: "all" } as const;

export function libraryView(state: LibraryFilterState): LibraryView {
  const labelFiltered = state.labelId !== LABEL_FILTER_ALL;
  const kind = labelFiltered ? "label" : ORIGIN_VIEWS[state.seed];
  const narrowedOtherwise =
    state.q.trim() !== "" ||
    state.type !== TYPE_FILTER_ALL ||
    parseYear(state.yearFrom) !== undefined ||
    parseYear(state.yearTo) !== undefined;
  if (narrowedOtherwise) return { kind, presetCount: null };
  const presetCount: LibraryPresetCount =
    kind === "label" ? { kind: "label", labelId: state.labelId, origin: state.seed } : { kind };
  return { kind, presetCount };
}

/** The view's count from `GET /papers/counts` (a label's per origin, see `LibraryPresetCount`). */
export function presetCountValue(counts: LibraryCounts, preset: LibraryPresetCount): number {
  switch (preset.kind) {
    case "all":
      return counts.all ?? 0;
    case "seeds":
      return counts.seeds ?? 0;
    case "explored":
      return counts.explored ?? 0;
    case "label": {
      const total = counts.labels?.[preset.labelId] ?? 0;
      const seeds = counts.label_seeds?.[preset.labelId] ?? 0;
      if (preset.origin === "all") return total;
      return preset.origin === "seed" ? seeds : Math.max(0, total - seeds);
    }
  }
}

// --- URL round-trip ---------------------------------------------------------------
//
// The library route has no `validateSearch` in the frozen route table, so the search params
// are read loosely (`useSearch({ strict: false })`) and written through `navigate`; only
// non-default values are serialized, so `/library` stays clean. R4: the removed controls'
// params (`status`, `needs_pdf`, `show_unexplored`, `pool_id`) are deliberately not read.
// F1: the seeds are the default, so `seed` is written only as `explored` or `all`; the legacy
// `seed=seed` reads as the default (`isLegacySeedSearch` tells the page to drop it).

const SEARCH_KEYS = {
  q: "q",
  seed: "seed",
  type: "type",
  labelId: "label_id",
  yearFrom: "year_from",
  yearTo: "year_to",
  sort: "sort",
} as const;

/** A non-empty string param; with `numbers`, a number the router parsed from the URL too
 * (`?year_from=2016` and `?q=2017` arrive as numbers). */
function nonEmptyString(value: unknown, { numbers = false } = {}): string | undefined {
  if (numbers && typeof value === "number" && Number.isFinite(value)) return String(value);
  return typeof value === "string" && value !== "" ? value : undefined;
}

function isLibrarySort(value: string | undefined): value is LibrarySort {
  return LIBRARY_SORTS.some((sort) => sort.value === value);
}

/** UI filter state → URL search params (defaults omitted). Valid years are written as numbers
 * (`?year_from=2016`, not the quoted string the router would otherwise keep). */
export function filtersToSearch(state: LibraryFilterState): Record<string, string | number> {
  const search: Record<string, string | number> = {};
  const q = state.q.trim();
  if (q !== "") search[SEARCH_KEYS.q] = q;
  if (state.seed !== DEFAULT_SEED) search[SEARCH_KEYS.seed] = state.seed;
  if (state.type !== TYPE_FILTER_ALL) search[SEARCH_KEYS.type] = state.type;
  if (state.labelId !== LABEL_FILTER_ALL) search[SEARCH_KEYS.labelId] = state.labelId;
  const yearFrom = parseYear(state.yearFrom);
  if (yearFrom !== undefined) search[SEARCH_KEYS.yearFrom] = yearFrom;
  const yearTo = parseYear(state.yearTo);
  if (yearTo !== undefined) search[SEARCH_KEYS.yearTo] = yearTo;
  if (state.sort !== DEFAULT_SORT) search[SEARCH_KEYS.sort] = state.sort;
  return search;
}

/** URL search params → UI filter state (merged over the initial state; unknown values fall
 * back, and the removed controls' params are ignored). */
export function searchToFilters(search: Record<string, unknown>): LibraryFilterState {
  const state = { ...INITIAL_FILTERS };
  const q = nonEmptyString(search[SEARCH_KEYS.q], { numbers: true });
  if (q !== undefined) state.q = q;
  const seed = nonEmptyString(search[SEARCH_KEYS.seed]);
  if (seed === "all" || seed === "explored") state.seed = seed;
  const type = nonEmptyString(search[SEARCH_KEYS.type]);
  if (type !== undefined) state.type = type;
  const labelId = nonEmptyString(search[SEARCH_KEYS.labelId]);
  if (labelId !== undefined) state.labelId = labelId;
  const yearFrom = nonEmptyString(search[SEARCH_KEYS.yearFrom], { numbers: true });
  if (yearFrom !== undefined) state.yearFrom = yearFrom;
  const yearTo = nonEmptyString(search[SEARCH_KEYS.yearTo], { numbers: true });
  if (yearTo !== undefined) state.yearTo = yearTo;
  const sort = nonEmptyString(search[SEARCH_KEYS.sort]);
  if (isLibrarySort(sort)) state.sort = sort;
  return state;
}

/** Whether the URL still carries the pre-F1 `seed=seed` (now the default: no param). */
export function isLegacySeedSearch(search: Record<string, unknown>): boolean {
  return search[SEARCH_KEYS.seed] === DEFAULT_SEED;
}
