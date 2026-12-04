/**
 * Search params of the search page (`/search?q=…&mode=…&scope=…&…`), mirroring the query
 * parameters of `GET /api/v1/search` (planning/2026-12-04-sprint-4.md, objective 3). Validated
 * here so the frozen route table stays typed. Created by T39; T46 owns this file.
 */

export const SEARCH_MODES = ["hybrid", "fulltext", "semantic"] as const;
export const SEARCH_SCOPES = ["library", "all"] as const;

export type SearchMode = (typeof SEARCH_MODES)[number];
export type SearchScope = (typeof SEARCH_SCOPES)[number];

export interface SearchPageSearch {
  q?: string;
  mode?: SearchMode;
  scope?: SearchScope;
  /** Primary paper type key. */
  type?: string;
  label?: string;
  pool?: string;
  yearFrom?: number;
  yearTo?: number;
  status?: string;
  /** Only papers citing this paper id… */
  cites?: string;
  /** …with this citation type key. */
  citationType?: string;
  /** 1-based result page. */
  page?: number;
}

function nonEmpty(value: unknown): string | undefined {
  return typeof value === "string" && value !== "" ? value : undefined;
}

function int(value: unknown, min: number): number | undefined {
  const n = typeof value === "number" ? value : typeof value === "string" ? Number(value) : NaN;
  return Number.isInteger(n) && n >= min ? n : undefined;
}

function oneOf<T extends string>(values: readonly T[], value: unknown): T | undefined {
  return typeof value === "string" && (values as readonly string[]).includes(value)
    ? (value as T)
    : undefined;
}

export function validateSearchPageSearch(search: Record<string, unknown>): SearchPageSearch {
  return {
    q: nonEmpty(search.q),
    mode: oneOf(SEARCH_MODES, search.mode),
    scope: oneOf(SEARCH_SCOPES, search.scope),
    type: nonEmpty(search.type),
    label: nonEmpty(search.label),
    pool: nonEmpty(search.pool),
    yearFrom: int(search.yearFrom, 0),
    yearTo: int(search.yearTo, 0),
    status: nonEmpty(search.status),
    cites: nonEmpty(search.cites),
    citationType: nonEmpty(search.citationType),
    page: int(search.page, 1),
  };
}
