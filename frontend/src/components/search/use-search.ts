/**
 * Data hook for `GET /api/v1/search` (T40 contract, implemented by T44; design §7): one query
 * per parameter set, cached under `queryKeys.search.results(query)` so a parameter change is a
 * new cache entry and a refetch of the same entry is shared. The query is disabled without a
 * non-empty `q` — the page shows the syntax help instead of searching. While another parameter
 * set loads, the previous results stay (`isPlaceholderData`).
 *
 * Any non-2xx response is thrown as `ApiRequestError` (with the HTTP status), which the page
 * turns into the degraded / 503 / generic error states.
 */

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import type { components, paths } from "@/api/schema";
import { unwrap } from "@/components/papers/use-papers";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import type { SearchApiParams } from "@/routes/search/search-params";

export type SearchResponse = components["schemas"]["SearchResponse"];
export type SearchResult = components["schemas"]["SearchResult"];
export type SearchPassage = components["schemas"]["SearchPassage"];
export type SnippetSegment = components["schemas"]["SnippetSegment"];
export type SearchMatch = components["schemas"]["SearchMatch"];
export type PassageKind = components["schemas"]["PassageKind"];
export type AnnotationColor = components["schemas"]["AnnotationColor"];

/** The generated query-parameter type of `GET /api/v1/search` (absent keys are not serialized). */
type SearchQuery = paths["/api/v1/search"]["get"]["parameters"]["query"];

/** API-level params ({@link SearchApiParams}) → the generated query object; `undefined` keys
 * are dropped by openapi-fetch. */
export function toSearchQuery(params: SearchApiParams): SearchQuery {
  return {
    q: params.q,
    mode: params.mode,
    scope: params.scope,
    type: params.type,
    label_id: params.label_id,
    pool_id: params.pool_id,
    year_from: params.year_from,
    year_to: params.year_to,
    status: params.status,
    cites: params.cites,
    citation_type: params.citation_type,
    limit: params.limit,
    offset: params.offset,
  };
}

/** `GET /api/v1/search` for one parameter set. `enabled: false` while `q` is empty. */
export function useSearchResults(params: SearchApiParams) {
  const query = toSearchQuery(params);
  return useQuery({
    queryKey: queryKeys.search.results(query),
    queryFn: () => unwrap<SearchResponse>(api.GET("/api/v1/search", { params: { query } })),
    enabled: params.q.trim() !== "",
    // A new page or filter keeps the current results on screen (dimmed) until the answer
    // arrives, instead of flashing skeletons: no layout shift between pages.
    placeholderData: keepPreviousData,
  });
}
