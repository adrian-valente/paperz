/**
 * The one-line summary of the search page (slide 07: "23 results · Hybrid · library and
 * references · any year"), shown under the query whether Refine is open or not, so what is
 * active is always visible. Pure, so it is unit-tested without the page.
 */

import {
  SEARCH_MODE_LABELS,
  SEARCH_STATUS_LABELS,
  type SearchPageSearch,
} from "@/routes/search/search-params";

/** "any year", "2016–2020", "from 2016", "until 2020". */
export function yearRangeText(yearFrom?: number, yearTo?: number): string {
  if (yearFrom != null && yearTo != null) return yearFrom === yearTo ? String(yearFrom) : `${yearFrom}–${yearTo}`;
  if (yearFrom != null) return `from ${yearFrom}`;
  if (yearTo != null) return `until ${yearTo}`;
  return "any year";
}

/** "1 result", "23 results". */
export function resultCountText(total: number): string {
  return `${total} ${total === 1 ? "result" : "results"}`;
}

/** Display names of the ids in the URL, when the page knows them. */
export interface SummaryNames {
  type?: string | null;
  label?: string | null;
  pool?: string | null;
  citationType?: string | null;
}

/** The refinements in reading order: mode, scope, years, then any type, label, status and
 * citation type filter. (The citing paper has its own pill.) */
export function refineSummary(search: SearchPageSearch, names: SummaryNames = {}): string[] {
  const parts = [
    SEARCH_MODE_LABELS[search.mode ?? "hybrid"],
    search.scope === "all" ? "library and references" : "library",
    yearRangeText(search.yearFrom, search.yearTo),
  ];
  if (search.type != null) parts.push(names.type ?? search.type);
  if (search.label != null) parts.push(names.label ?? "one label");
  else if (search.pool != null) parts.push(`any label in ${names.pool ?? "a pool"}`);
  if (search.status != null) parts.push(SEARCH_STATUS_LABELS[search.status]);
  if (search.citationType != null) parts.push(`cited as ${names.citationType ?? search.citationType}`);
  return parts;
}

/** Whether anything differs from the defaults (mode, scope, filters, citing paper). */
export function hasRefinements(search: SearchPageSearch): boolean {
  return (
    (search.mode != null && search.mode !== "hybrid") ||
    search.scope === "all" ||
    search.type != null ||
    search.label != null ||
    search.pool != null ||
    search.yearFrom != null ||
    search.yearTo != null ||
    search.status != null ||
    search.cites != null ||
    search.citationType != null
  );
}
