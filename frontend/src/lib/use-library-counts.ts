/**
 * `GET /api/v1/papers/counts` — the library counts (`all`, `needs_pdf`, `labels`: library papers
 * per effective label). Shared by the sidebar, the library header and its Label picker. The key
 * lives under `["papers"]`, so every paper event that invalidates `queryKeys.papers.all` refreshes
 * the counts too.
 */

import { useQuery } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { unwrap } from "@/components/papers/use-papers";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export type LibraryCounts = components["schemas"]["LibraryCounts"];

/** The counts; `data` is undefined while loading (render skeleton counts, not zeros). */
export function useLibraryCounts() {
  return useQuery({
    queryKey: queryKeys.papers.counts(),
    queryFn: () => unwrap<LibraryCounts>(api.GET("/api/v1/papers/counts")),
    staleTime: 30_000,
  });
}
