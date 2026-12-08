/**
 * Sprint 5: `GET /api/v1/papers/counts` — the library preset counts (all, seeds, explored,
 * needs PDF) and the number of library papers per effective label. Shared by the sidebar
 * (source list) and the library header. The key lives under `["papers"]`, so every paper event
 * that invalidates `queryKeys.papers.all` refreshes the counts too.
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

/** The count of one label, or 0 when no library paper carries it. */
export function labelCount(counts: LibraryCounts | undefined, labelId: string): number {
  return counts?.labels?.[labelId] ?? 0;
}
