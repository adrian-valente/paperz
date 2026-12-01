/**
 * Data hooks for sprint-3 labels (design §4.5, §9.5; T30 contract, T33 backend): the label
 * pools, one pool's labels (with aliases, for search-by-alias), and the paper-label mutations
 * used by the paper page's labels section (`POST/DELETE /papers/{id}/labels`).
 *
 * Cache keys are the shared `queryKeys.labels.*` so the SSE `label.created` event refreshes
 * them; paper-label mutations invalidate the paper's detail, the library lists (their label
 * chips) and the graph (its node payload carries label ids).
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

import { ApiRequestError, unwrap } from "@/components/papers/use-papers";

export type LabelPoolOut = components["schemas"]["LabelPoolOut"];
export type LabelPoolListResponse = components["schemas"]["LabelPoolListResponse"];
export type LabelOut = components["schemas"]["LabelOut"];
export type LabelListResponse = components["schemas"]["LabelListResponse"];
export type PaperLabelOut = components["schemas"]["PaperLabelOut"];
export type PaperLabelPoolOut = components["schemas"]["PaperLabelPoolOut"];
export type PaperLabelChip = components["schemas"]["PaperLabelChip"];
export type PaperLabelAddRequest = components["schemas"]["PaperLabelAddRequest"];
export type PaperLabelSource = components["schemas"]["PaperLabelSource"];
export type ClassificationBasis = components["schemas"]["ClassificationBasis"];

/** `GET /api/v1/label-pools` — all pools, active first (archived last), each with label count. */
export function useLabelPools() {
  return useQuery({
    queryKey: queryKeys.labels.pools(),
    queryFn: () =>
      unwrap<LabelPoolListResponse>(api.GET("/api/v1/label-pools")),
  });
}

/**
 * `GET /api/v1/label-pools/{pool_id}/labels` — one pool's labels (name, aliases, paper count,
 * creator), ordered by name. Used by the pickers so searching matches aliases too (design §9.5).
 * Disabled while no pool is selected.
 */
export function usePoolLabels(poolId: string | null) {
  return useQuery({
    queryKey: queryKeys.labels.list(poolId ?? "none"),
    queryFn: () =>
      unwrap<LabelListResponse>(
        api.GET("/api/v1/label-pools/{pool_id}/labels", {
          params: { path: { pool_id: poolId ?? "" } },
        }),
      ),
    enabled: poolId != null,
  });
}

/** Invalidate everything a paper-label change touches: the paper detail, the library label
 * chips, the label queries (a create may add a label) and the graph node payload. */
function useInvalidatePaperLabels(paperId: string) {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.papers.lists() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    void queryClient.invalidateQueries({ queryKey: ["graph"] });
  };
}

/**
 * `POST /api/v1/papers/{paper_id}/labels` — put a label on a paper as a human. The body either
 * references an existing ``label_id`` or creates a new label from ``pool_id`` + ``name``
 * (``created_by = user``). 409 when the paper already carries the label.
 */
export function useAddPaperLabel(paperId: string) {
  const invalidate = useInvalidatePaperLabels(paperId);
  return useMutation({
    mutationFn: async (body: PaperLabelAddRequest): Promise<PaperLabelOut> =>
      unwrap<PaperLabelOut>(
        api.POST("/api/v1/papers/{paper_id}/labels", {
          params: { path: { paper_id: paperId } },
          body,
        }),
      ),
    onSuccess: invalidate,
  });
}

/**
 * `DELETE /api/v1/papers/{paper_id}/labels/{label_id}` — remove a label as a human (204; the
 * backend writes the ``rejected`` marker, so reprocessing never re-adds it).
 */
export function useRemovePaperLabel(paperId: string) {
  const invalidate = useInvalidatePaperLabels(paperId);
  return useMutation({
    mutationFn: async (labelId: string): Promise<void> => {
      const { error, response } = await api.DELETE(
        "/api/v1/papers/{paper_id}/labels/{label_id}",
        { params: { path: { paper_id: paperId, label_id: labelId } } },
      );
      if (error !== undefined) throw new ApiRequestError(error, response.status);
    },
    onSuccess: invalidate,
  });
}
