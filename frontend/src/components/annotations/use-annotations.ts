/**
 * Data hooks for PDF annotations (planning T47; API contract from T40, implemented by T45):
 *
 * - `GET /api/v1/papers/{paper_id}/annotations` under `queryKeys.annotations.paper(paperId)` —
 *   the `annotation.changed` SSE event invalidates exactly this key (and the paper detail), so
 *   other users' changes appear without a reload (`lib/events.ts`);
 * - `POST /api/v1/papers/{paper_id}/annotations` with an optimistic insert into that cache,
 *   rolled back on error;
 * - `PATCH/DELETE /api/v1/annotations/{annotation_id}`, updating the cache in place.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { useSession } from "@/lib/auth";
import { queryKeys } from "@/lib/query-keys";
import { firstRectY0 } from "@/components/annotations/rects";
import { ApiRequestError, unwrap } from "@/components/papers/use-papers";

export type AnnotationOut = components["schemas"]["AnnotationOut"];
export type AnnotationCreate = components["schemas"]["AnnotationCreate"];
export type AnnotationUpdate = components["schemas"]["AnnotationUpdate"];
export type PaperAnnotationsResponse = components["schemas"]["PaperAnnotationsResponse"];
export type NormalizedRectOut = components["schemas"]["NormalizedRect"];

/** `MAX_QUOTE_CHARS` / `MAX_NOTE_CHARS` in `backend/paperz/contracts/annotations.py`. */
export const MAX_QUOTE_CHARS = 5_000;
export const MAX_NOTE_CHARS = 10_000;

/** `GET /api/v1/papers/{paper_id}/annotations` — current-PDF and other-PDF groups. */
export function usePaperAnnotations(paperId: string) {
  return useQuery({
    queryKey: queryKeys.annotations.paper(paperId),
    queryFn: () =>
      unwrap<PaperAnnotationsResponse>(
        api.GET("/api/v1/papers/{paper_id}/annotations", { params: { path: { paper_id: paperId } } }),
      ),
  });
}

/** All annotations of a response, both groups, in one list. */
export function allAnnotations(data: PaperAnnotationsResponse | undefined): AnnotationOut[] {
  return [...(data?.current ?? []), ...(data?.other_pdfs ?? [])];
}

/** A stable empty list, so derived arrays keep their identity across renders. */
export const NO_ANNOTATIONS: readonly AnnotationOut[] = [];

/**
 * Annotations grouped by page (ascending), within a page by the first rect's y — the sidebar's
 * and the paper page section's display order.
 */
export function groupByPage(
  annotations: readonly AnnotationOut[],
): [number, AnnotationOut[]][] {
  const byPage = new Map<number, AnnotationOut[]>();
  for (const annotation of annotations) {
    const list = byPage.get(annotation.page) ?? [];
    list.push(annotation);
    byPage.set(annotation.page, list);
  }
  return [...byPage.entries()]
    .sort(([a], [b]) => a - b)
    .map(([page, list]) => [
      page,
      [...list].sort((a, b) => firstRectY0(a.rects) - firstRectY0(b.rects)),
    ] as [number, AnnotationOut[]]);
}

/** Replace one annotation in whichever group holds it. */
function withReplaced(
  data: PaperAnnotationsResponse | undefined,
  annotation: AnnotationOut,
): PaperAnnotationsResponse | undefined {
  if (data == null) return data;
  const replace = (list: AnnotationOut[] | undefined): AnnotationOut[] | undefined =>
    list?.map((item) => (item.id === annotation.id ? annotation : item));
  return { ...data, current: replace(data.current), other_pdfs: replace(data.other_pdfs) };
}

/** Remove one annotation from whichever group holds it. */
function withRemoved(
  data: PaperAnnotationsResponse | undefined,
  annotationId: string,
): PaperAnnotationsResponse | undefined {
  if (data == null) return data;
  const drop = (list: AnnotationOut[] | undefined): AnnotationOut[] | undefined =>
    list?.filter((item) => item.id !== annotationId);
  return { ...data, current: drop(data.current), other_pdfs: drop(data.other_pdfs) };
}

let optimisticCounter = 0;

/**
 * `POST /api/v1/papers/{paper_id}/annotations` — create a highlight. The new annotation is
 * inserted into the cache optimistically (with a temporary id and the session user as author);
 * on error the previous cache is restored, so nothing is left behind.
 */
export function useCreateAnnotation(paperId: string) {
  const queryClient = useQueryClient();
  const session = useSession();
  const key = queryKeys.annotations.paper(paperId);
  return useMutation({
    mutationFn: async (body: AnnotationCreate): Promise<AnnotationOut> =>
      unwrap<AnnotationOut>(
        api.POST("/api/v1/papers/{paper_id}/annotations", {
          params: { path: { paper_id: paperId } },
          body,
        }),
      ),
    onMutate: async (body) => {
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<PaperAnnotationsResponse>(key);
      optimisticCounter += 1;
      const optimisticId = `optimistic-${optimisticCounter}`;
      const now = new Date().toISOString();
      const optimistic: AnnotationOut = {
        id: optimisticId,
        paper_id: paperId,
        artifact_id: body.artifact_id,
        page: body.page,
        rects: body.rects,
        quote: body.quote,
        note_md: body.note_md ?? null,
        color: body.color,
        author: {
          id: session.data?.id ?? "",
          name: session.data?.name ?? "You",
        },
        can_edit: true,
        can_delete: true,
        created_at: now,
        updated_at: now,
      };
      queryClient.setQueryData<PaperAnnotationsResponse>(key, (old) => ({
        current_artifact_id: old?.current_artifact_id ?? body.artifact_id,
        current: [...(old?.current ?? []), optimistic],
        other_pdfs: old?.other_pdfs ?? [],
      }));
      return { previous, optimisticId };
    },
    onError: (_error, _body, context) => {
      // `setQueryData` with `undefined` would bail out, so roll back to an empty response when
      // there was no previous data (the onSettled invalidation refetches anyway).
      queryClient.setQueryData(key, context?.previous ?? { current_artifact_id: null, current: [], other_pdfs: [] });
    },
    onSuccess: (created, _body, context) => {
      // Upsert by id: replace the optimistic row AND any row with the server id (an
      // `annotation.changed` refetch may already have delivered it) — never append a second
      // copy. The row lands in the group its artifact belongs to.
      queryClient.setQueryData<PaperAnnotationsResponse>(key, (old) => {
        const base: PaperAnnotationsResponse =
          old ?? { current_artifact_id: created.artifact_id, current: [], other_pdfs: [] };
        const strip = (list: AnnotationOut[] | undefined): AnnotationOut[] =>
          (list ?? []).filter(
            (item) => item.id !== context?.optimisticId && item.id !== created.id,
          );
        const current = strip(base.current);
        const otherPdfs = strip(base.other_pdfs);
        const isCurrent = created.artifact_id === (base.current_artifact_id ?? created.artifact_id);
        return {
          ...base,
          current: isCurrent ? [...current, created] : current,
          other_pdfs: isCurrent ? otherPdfs : [...otherPdfs, created],
        };
      });
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
    },
  });
}

/** `PATCH /api/v1/annotations/{annotation_id}` — edit color/note (author only, T45). */
export function useUpdateAnnotation(paperId: string) {
  const queryClient = useQueryClient();
  const key = queryKeys.annotations.paper(paperId);
  return useMutation({
    mutationFn: async ({
      annotationId,
      body,
    }: {
      annotationId: string;
      body: AnnotationUpdate;
    }): Promise<AnnotationOut> =>
      unwrap<AnnotationOut>(
        api.PATCH("/api/v1/annotations/{annotation_id}", {
          params: { path: { annotation_id: annotationId } },
          body,
        }),
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData<PaperAnnotationsResponse>(key, (old) => withReplaced(old, updated));
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
    },
  });
}

/** `DELETE /api/v1/annotations/{annotation_id}` — author or admin (T45). */
export function useDeleteAnnotation(paperId: string) {
  const queryClient = useQueryClient();
  const key = queryKeys.annotations.paper(paperId);
  return useMutation({
    mutationFn: async (annotationId: string): Promise<void> => {
      // 204 No Content on success (like the label removal).
      const { error, response } = await api.DELETE("/api/v1/annotations/{annotation_id}", {
        params: { path: { annotation_id: annotationId } },
      });
      if (error !== undefined) throw new ApiRequestError(error, response.status);
    },
    onSuccess: (_data, annotationId) => {
      queryClient.setQueryData<PaperAnnotationsResponse>(key, (old) => withRemoved(old, annotationId));
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: key });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
    },
  });
}
