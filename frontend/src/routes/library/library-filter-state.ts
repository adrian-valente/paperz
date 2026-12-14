/**
 * Library filter state (UI level), its conversion to the `GET /api/v1/papers` query parameters,
 * and its round-trip through the URL search params (`/library?label_id=…&type=…`).
 * Kept separate from the filter components so those only export components.
 *
 * The filters are pills over the URL params; the API takes the same params except where noted
 * (the list is library-only, so there is no origin parameter any more; a legacy `pool` /
 * `pool_id` param in an old URL is ignored, never an error):
 * - Type (`type`): a paper-type key. "Not classified" (`unanalyzed`) is filtered client-side
 *   instead, because the API's `type` parameter takes a type key.
 * - Label (`label_id`): one combobox over the whole label vocabulary.
 * - Year (`year_from` / `year_to`): only the years the API validates (1000–3000), so a
 *   half-typed year never reaches it.
 * The search box is the free-form `q` (title, author, year, label), sent as-is. The API sorts
 * (`sort`) with a keyset cursor, so every order pages correctly; each order names the headings
 * the reading list groups its rows under. The view helpers name the page ("All papers", a
 * label…) and tell which preset count of `GET /papers/counts` applies.
 */

import type { components } from "@/api/schema";
import type { LibraryFilters, PaperListItem } from "@/components/papers/use-papers";
import type { LibraryCounts } from "@/lib/use-library-counts";
import type { ReadingListGrouping } from "@/routes/library/reading-list-entries";

/** The type filter's special values; anything else is a paper-type key. */
export const TYPE_FILTER_ALL = "all";
export const TYPE_FILTER_UNANALYZED = "unanalyzed";

/** The label filter's "no filter" value. */
export const LABEL_FILTER_ALL = "all";

/** The year range the API accepts (`year_from` / `year_to`, 1000–3000). */
const YEAR_MIN = 1000;
const YEAR_MAX = 3000;

/**
 * The list orders of `GET /api/v1/papers` (`sort`), sorted server-side over the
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

const DEFAULT_SORT: LibrarySort = "recent";

/** The reading list's headings under an order. */
export function sortGrouping(sort: LibrarySort): ReadingListGrouping {
  return LIBRARY_SORTS.find((option) => option.value === sort)?.grouping ?? "none";
}

export interface LibraryFilterState {
  q: string;
  /** Paper-type key, "unanalyzed", or "all". Sent server-side as `type` when it is a key. */
  type: string;
  /** Label id (any label of the vocabulary), or "all"; sent server-side as `label_id`. */
  labelId: string;
  yearFrom: string;
  yearTo: string;
  sort: LibrarySort;
}

export const INITIAL_FILTERS: LibraryFilterState = {
  q: "",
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
 * The `GET /api/v1/papers` query parameters the library sends: `LibraryFilters` plus `sort`
 * (omitted for the default); `usePaperList` sends every field it is given. The list is
 * library-only server-side. `status` / `pdf_status` are for other callers (the
 * Needs-PDF page uses `status=needs_pdf`).
 */
export type LibraryQueryFilters = LibraryFilters & { sort?: LibrarySort };

/** UI filter state → API query parameters. */
export function toLibraryFilters(state: LibraryFilterState): LibraryQueryFilters {
  const q = state.q.trim();
  return {
    q: q === "" ? undefined : q,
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
 * Whether a library row matches the type filter where the API cannot apply it: only the
 * "Not classified" (`unanalyzed`) value is filtered client-side; type keys are filtered
 * server-side via the `type` parameter.
 */
export function matchesTypeFilter(paper: PaperListItem, filter: string): boolean {
  if (filter !== TYPE_FILTER_UNANALYZED) return true;
  return paper.primary_type == null;
}

/** Whether any filter (text, Type, Label, Year) narrows the list. */
export function hasNarrowingFilters(state: LibraryFilterState): boolean {
  return (
    state.q.trim() !== "" ||
    state.type !== TYPE_FILTER_ALL ||
    state.labelId !== LABEL_FILTER_ALL ||
    parseYear(state.yearFrom) !== undefined ||
    parseYear(state.yearTo) !== undefined
  );
}

/** Whether any filter differs from the default view (unfiltered). */
export function hasActiveFilters(state: LibraryFilterState): boolean {
  return hasNarrowingFilters(state);
}

/** The filters cleared (back to the default), keeping the sort. */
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

/** Which `LibraryCounts` field counts the current view, when one does. */
export type LibraryPresetCount = { kind: "all" } | { kind: "label"; labelId: string };

export interface LibraryView {
  /** What the page is named after: the label when filtered by one, else the library. */
  kind: "all" | "label";
  /** The preset count that equals this view's total, or null when other filters narrow it. */
  presetCount: LibraryPresetCount | null;
}

export function libraryView(state: LibraryFilterState): LibraryView {
  const labelFiltered = state.labelId !== LABEL_FILTER_ALL;
  const kind = labelFiltered ? "label" : "all";
  const narrowedOtherwise =
    state.q.trim() !== "" ||
    state.type !== TYPE_FILTER_ALL ||
    parseYear(state.yearFrom) !== undefined ||
    parseYear(state.yearTo) !== undefined;
  if (narrowedOtherwise) return { kind, presetCount: null };
  const presetCount: LibraryPresetCount =
    kind === "label" ? { kind: "label", labelId: state.labelId } : { kind };
  return { kind, presetCount };
}

/** The view's count from `GET /papers/counts` (see `LibraryPresetCount`). */
export function presetCountValue(counts: LibraryCounts, preset: LibraryPresetCount): number {
  switch (preset.kind) {
    case "all":
      return counts.all ?? 0;
    case "label":
      return counts.labels?.[preset.labelId] ?? 0;
  }
}

// --- URL round-trip ---------------------------------------------------------------
//
// The library route declares no `validateSearch` (`src/router.tsx`), so the search params
// are read loosely (`useSearch({ strict: false })`) and written through `navigate`; only
// non-default values are serialized, so `/library` stays clean, and other params are ignored.
const SEARCH_KEYS = {
  q: "q",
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
 * back, and other params are ignored). */
export function searchToFilters(search: Record<string, unknown>): LibraryFilterState {
  const state = { ...INITIAL_FILTERS };
  const q = nonEmptyString(search[SEARCH_KEYS.q], { numbers: true });
  if (q !== undefined) state.q = q;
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

