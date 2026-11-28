/**
 * Search params of the graph view (`/graph?center=<paperId>&hops=1|2`, or no center for the
 * whole library). Validated here so the frozen route table stays typed; T24 owns this file.
 */

export interface GraphSearch {
  center?: string;
  hops?: 1 | 2;
}

export function validateGraphSearch(search: Record<string, unknown>): GraphSearch {
  const center = typeof search.center === "string" && search.center !== "" ? search.center : undefined;
  const hops = search.hops === 2 || search.hops === "2" ? 2 : search.hops === 1 || search.hops === "1" ? 1 : undefined;
  return { center, hops };
}
