/**
 * Sprint 5: `GET /api/v1/papers/counts` — the library preset counts (all, seeds, explored,
 * needs PDF) and the number of library papers per effective label (`labels`) and, follow-up F1,
 * of seeds per label (`label_seeds`). Shared by the sidebar (source list), the library header
 * and its Label picker. The key lives under `["papers"]`, so every paper event that invalidates
 * `queryKeys.papers.all` refreshes the counts too.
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
