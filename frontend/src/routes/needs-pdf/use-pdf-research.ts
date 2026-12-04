/**
 * Data hooks for the open-access PDF re-search (sprint 4, T48): `POST /api/v1/papers/{id}/pdf-research`
 * (one paper, any user) and `POST /api/v1/papers/pdf-research` (all needs_pdf papers, admin —
 * `estimate_only: true` counts them, `false` enqueues them at the lowest queue priority).
 *
 * The re-search never runs in the request: it only re-queues the paper's `pdf_search` work, which
 * the worker then runs one paper at a time through the normal queue. A found PDF continues through
 * parse and analyze (the paid analysis the confirm dialog warns about).
 */

import { useMutation, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { unwrap } from "@/components/papers/use-papers";

export type PdfResearchRequest = components["schemas"]["PdfResearchRequest"];
export type PdfResearchResponse = components["schemas"]["PdfResearchResponse"];
export type PdfResearchOneResponse = components["schemas"]["PdfResearchOneResponse"];

/**
 * `POST /api/v1/papers/{paper_id}/pdf-research` — re-search one needs_pdf paper's open-access PDF.
 * Idempotent: the API reports `enqueued: false` with a `skipped` reason when the paper already has
 * a queued/running item.
 */
export function usePdfResearchOne(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap<PdfResearchOneResponse>(
        api.POST("/api/v1/papers/{paper_id}/pdf-research", {
          params: { path: { paper_id: paperId } },
        }),
      ),
    onSuccess: () => {
      // The paper gets a queued `reprocess` item at the lowest priority.
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}

/**
 * `POST /api/v1/papers/pdf-research` with `estimate_only: true` — how many needs_pdf papers a
 * re-search of all of them would cover (the confirm dialog shows the count before anything is
 * enqueued). Admin only.
 */
export function useEstimatePdfResearchAll() {
  return useMutation({
    mutationFn: () =>
      unwrap<PdfResearchResponse>(
        api.POST("/api/v1/papers/pdf-research", { body: { estimate_only: true } }),
      ),
  });
}

/**
 * `POST /api/v1/papers/pdf-research` with `estimate_only: false` — enqueue the re-search of all
 * needs_pdf papers (admin), each at the lowest queue priority. Admin only.
 */
export function usePdfResearchAll() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap<PdfResearchResponse>(
        api.POST("/api/v1/papers/pdf-research", { body: { estimate_only: false } }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}
