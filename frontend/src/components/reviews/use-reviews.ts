/**
 * Data hooks for the live review pages (T35; T30 contract, design §6.8; R2: pages are built only
 * on explicit request — no schedule). Every HTTP call goes through `api` from `@/lib/api`; cache
 * keys come from `@/lib/query-keys` so the SSE events (`review.updated`, `review.build`) refresh
 * these views live.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { ApiRequestError } from "@/components/papers/use-papers";
import {
  clearReviewBuild,
  landedOn,
  startReviewBuild,
  useReviewBuild,
  type ReviewBuild,
} from "@/components/reviews/review-build-store";

export type ReviewPageOut = components["schemas"]["ReviewPageOut"];
export type ReviewPageUpdate = components["schemas"]["ReviewPageUpdate"];
export type ReviewPageSaveResponse = components["schemas"]["ReviewPageSaveResponse"];
export type ReviewRebuildRequest = components["schemas"]["ReviewRebuildRequest"];
export type ReviewRebuildResponse = components["schemas"]["ReviewRebuildResponse"];
export type ReviewBuildMode = components["schemas"]["ReviewBuildMode"];
export type ReviewRevisionOut = components["schemas"]["ReviewRevisionOut"];
export type ReviewRevisionSummary = components["schemas"]["ReviewRevisionSummary"];
export type ReviewRevisionListResponse = components["schemas"]["ReviewRevisionListResponse"];
export type ReviewStatusOut = components["schemas"]["ReviewStatusOut"];
export type ReviewTrigger = components["schemas"]["ReviewTrigger"];
export type ReviewAuthor = components["schemas"]["ReviewAuthor"];

/** Page size for the revision history (matches the API's default `limit`). */
export const REVISIONS_PAGE_SIZE = 50;

async function unwrap<T>(result: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await result;
  if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
  return data;
}

/**
 * `GET /api/v1/labels/{label_id}/review` — the live page (content, watermarks, pending count).
 * `enabled: false` waits (the labels overview loads a row's review state once it is on screen).
 */
export function useReviewPage(labelId: string, options: { enabled?: boolean; staleTime?: number } = {}) {
  return useQuery({
    queryKey: queryKeys.reviews.page(labelId),
    enabled: options.enabled ?? true,
    staleTime: options.staleTime,
    queryFn: () =>
      unwrap<ReviewPageOut>(
        api.GET("/api/v1/labels/{label_id}/review", { params: { path: { label_id: labelId } } }),
      ),
  });
}

/**
 * The label's build in flight (`review-build-store.ts`), reconciled with the page: once the page
 * shows the LLM revision the build wrote, the build is over (and forgotten).
 */
export function useLabelReviewBuild(labelId: string, page: ReviewPageOut | undefined): ReviewBuild | null {
  const build = useReviewBuild(labelId);
  const landed = build !== null && landedOn(build, page);
  useEffect(() => {
    if (landed) clearReviewBuild(labelId);
  }, [landed, labelId]);
  return landed ? null : build;
}

/** `GET /api/v1/labels/{label_id}/review/revisions` — history, newest first, without content. */
export function useReviewRevisions(labelId: string) {
  return useInfiniteQuery({
    queryKey: queryKeys.reviews.revisions(labelId),
    queryFn: ({ pageParam }) =>
      unwrap<ReviewRevisionListResponse>(
        api.GET("/api/v1/labels/{label_id}/review/revisions", {
          params: {
            path: { label_id: labelId },
            query: { cursor: pageParam, limit: REVISIONS_PAGE_SIZE },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

/**
 * `GET /api/v1/labels/{label_id}/review/revisions/{revision_id}` — one revision with its content
 * (for the diff view). Lives under the revisions prefix so a new revision invalidates it too.
 */
export function useReviewRevision(labelId: string, revisionId: string, enabled: boolean) {
  return useQuery({
    queryKey: [...queryKeys.reviews.revisions(labelId), revisionId],
    enabled,
    queryFn: () =>
      unwrap<ReviewRevisionOut>(
        api.GET("/api/v1/labels/{label_id}/review/revisions/{revision_id}", {
          params: { path: { label_id: labelId, revision_id: revisionId } },
        }),
      ),
  });
}

/** `GET /api/v1/reviews/status` — last run (with cost), labels pending an update, last run's cost. */
export function useReviewStatus(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.reviews.status(),
    enabled: options.enabled ?? true,
    queryFn: () => unwrap<ReviewStatusOut>(api.GET("/api/v1/reviews/status")),
  });
}

/**
 * `PUT /api/v1/labels/{label_id}/review` — save a human edit (`base_updated_at` is optimistic
 * concurrency). The response's `page` is written straight into the cache; `overwrote_newer` is
 * surfaced by the editor as a warning.
 */
export function useSaveReviewPage(labelId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ReviewPageUpdate) =>
      unwrap<ReviewPageSaveResponse>(
        api.PUT("/api/v1/labels/{label_id}/review", {
          params: { path: { label_id: labelId } },
          body,
        }),
      ),
    onSuccess: (response) => {
      queryClient.setQueryData(queryKeys.reviews.page(labelId), response.page);
      void queryClient.invalidateQueries({ queryKey: queryKeys.reviews.revisions(labelId) });
    },
  });
}

/**
 * `POST /api/v1/labels/{label_id}/review/rebuild` — the label page's build button (R2: the only
 * way a page is built — "Create review page" when the label has none, "Update now" / "Full
 * rebuild" otherwise). `estimate_only=true` returns the cost estimate (with the *effective*
 * mode); `estimate_only=false` defers the build as a job on the maintenance queue and returns
 * its `review_build_runs` id. A started build is recorded for the label page's live status line
 * (`review-build-store.ts`).
 */
export function useRebuildReviewPage(labelId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: ReviewRebuildRequest) =>
      unwrap<ReviewRebuildResponse>(
        api.POST("/api/v1/labels/{label_id}/review/rebuild", {
          params: { path: { label_id: labelId } },
          body,
        }),
      ),
    onSuccess: (response, body) => {
      if (!body.estimate_only) {
        const page = queryClient.getQueryData<ReviewPageOut>(queryKeys.reviews.page(labelId));
        startReviewBuild({
          labelId,
          runId: response.run_id ?? null,
          kind: page !== undefined && !page.has_page ? "write" : response.mode === "full" ? "rebuild" : "update",
          phase: "queued",
          startedAt: Date.now(),
          baseUpdatedAt: page?.updated_at ?? null,
        });
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.reviews.status() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.reviews.page(labelId) });
    },
  });
}

/**
 * `POST .../revisions/{revision_id}/restore` — restore an older revision (a new `restore`
 * revision is written, so restores are undoable too).
 */
export function useRestoreReviewRevision(labelId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (revisionId: string) =>
      unwrap<ReviewPageSaveResponse>(
        api.POST("/api/v1/labels/{label_id}/review/revisions/{revision_id}/restore", {
          params: { path: { label_id: labelId, revision_id: revisionId } },
        }),
      ),
    onSuccess: (response) => {
      queryClient.setQueryData(queryKeys.reviews.page(labelId), response.page);
      void queryClient.invalidateQueries({ queryKey: queryKeys.reviews.revisions(labelId) });
    },
  });
}
