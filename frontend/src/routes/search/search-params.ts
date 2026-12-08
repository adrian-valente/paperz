/**
 * Search params of the search page (`/search?q=…&mode=…&scope=…&…`), mirroring the query
 * parameters of `GET /api/v1/search` (planning/2026-12-04-sprint-4.md, objective 3; design §7).
 * Validated here so the frozen route table stays typed. Created by T39; T46 owns this file.
 *
 * Besides `validateSearchPageSearch` (the route's `validateSearch`), this module owns the two
 * mappings the page needs: URL search params → `GET /api/v1/search` query params
 * ({@link searchToApiParams}, with `page` mapped to `limit`/`offset`) and back to URL search
 * params for `navigate` ({@link searchToUrlParams}, defaults omitted).
 */

export const SEARCH_MODES = ["hybrid", "fulltext", "semantic"] as const;
export const SEARCH_SCOPES = ["library", "all"] as const;
/** The `PaperStatus` values (design §5), so a URL `status` is always a value the API accepts. */
export const PAPER_STATUSES = [
  "queued",
  "resolving",
  "pdf_search",
  "needs_pdf",
  "parsing",
  "analyzing",
  "exploring",
  "ready",
  "failed",
] as const;

/** The words of the modes in the interface (slide 07: Match Hybrid / Text / Meaning). */
export const SEARCH_MODE_LABELS: Record<(typeof SEARCH_MODES)[number], string> = {
  hybrid: "Hybrid",
  fulltext: "Text",
  semantic: "Meaning",
};

/** The words of the statuses in the Status filter. */
export const SEARCH_STATUS_LABELS: Record<(typeof PAPER_STATUSES)[number], string> = {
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

export type SearchMode = (typeof SEARCH_MODES)[number];
export type SearchScope = (typeof SEARCH_SCOPES)[number];
export type PaperStatusParam = (typeof PAPER_STATUSES)[number];

/** A type alias (not an interface) so a validated state is assignable to `Record<string, unknown>`. */
export type SearchPageSearch = {
  q?: string;
  mode?: SearchMode;
  scope?: SearchScope;
  /** Primary paper type key. */
  type?: string;
  label?: string;
  pool?: string;
  yearFrom?: number;
  yearTo?: number;
  status?: PaperStatusParam;
  /** Only papers citing this paper id… */
  cites?: string;
  /** …with this citation type key. */
  citationType?: string;
  /** 1-based result page. */
  page?: number;
};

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
    status: oneOf(PAPER_STATUSES, search.status),
    cites: nonEmpty(search.cites),
    citationType: nonEmpty(search.citationType),
    page: int(search.page, 1),
  };
}

// --- URL search params → API query params -----------------------------------------
//
// The URL uses camelCase (`yearFrom`, `citationType`, …) and a 1-based `page`; the API
// (`GET /api/v1/search`, T40 contract in `backend/paperz/api/search.py`) uses snake_case
// (`year_from`, `citation_type`, …) and `limit`/`offset`.

/** The search page size; `PAGE_SIZE_DEFAULT` of `paperz.contracts.search` (backend constant). */
export const SEARCH_PAGE_SIZE = 20;

/** The query parameters of `GET /api/v1/search` the page sends (all optional but `q`). */
export interface SearchApiParams {
  q: string;
  mode?: SearchMode;
  scope?: SearchScope;
  type?: string;
  label_id?: string;
  pool_id?: string;
  year_from?: number;
  year_to?: number;
  status?: PaperStatusParam;
  cites?: string;
  citation_type?: string;
  limit: number;
  offset: number;
}

/** URL search params → `GET /api/v1/search` query params. `page` (1-based) becomes
 * `limit`/`offset`; `label`/`pool`/`citationType` become `label_id`/`pool_id`/`citation_type`. */
export function searchToApiParams(search: SearchPageSearch): SearchApiParams {
  const page = search.page ?? 1;
  return {
    q: search.q ?? "",
    mode: search.mode,
    scope: search.scope,
    type: search.type,
    label_id: search.label,
    pool_id: search.pool,
    year_from: search.yearFrom,
    year_to: search.yearTo,
    status: search.status,
    cites: search.cites,
    citation_type: search.citationType,
    limit: SEARCH_PAGE_SIZE,
    offset: (page - 1) * SEARCH_PAGE_SIZE,
  };
}

// --- URL search params for `navigate` ----------------------------------------------
//
// Only non-default values are serialized, so `/search` stays clean and a shared link carries
// exactly what differs from the defaults (mode `hybrid`, scope `library`, page 1).

/** UI state → URL search params for `navigate({ to: "/search", search })`; defaults omitted. */
export function searchToUrlParams(search: SearchPageSearch): SearchPageSearch {
  const out: SearchPageSearch = {};
  if (search.q != null && search.q !== "") out.q = search.q;
  if (search.mode != null && search.mode !== "hybrid") out.mode = search.mode;
  if (search.scope != null && search.scope !== "library") out.scope = search.scope;
  if (search.type != null) out.type = search.type;
  if (search.label != null) out.label = search.label;
  if (search.pool != null) out.pool = search.pool;
  if (search.yearFrom != null) out.yearFrom = search.yearFrom;
  if (search.yearTo != null) out.yearTo = search.yearTo;
  if (search.status != null) out.status = search.status;
  if (search.cites != null) out.cites = search.cites;
  if (search.citationType != null) out.citationType = search.citationType;
  if (search.page != null && search.page > 1) out.page = search.page;
  return out;
}
