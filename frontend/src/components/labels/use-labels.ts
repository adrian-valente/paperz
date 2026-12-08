/**
 * Data hooks for label pools, labels and the recently-created feed (T35; T30 contract,
 * design §4.5/§9.5). Every HTTP call goes through `api` from `@/lib/api` and every cache entry
 * uses a key from `@/lib/query-keys`, so the SSE stream (`label.created` invalidates
 * `["labels"]`) refreshes these views live.
 */

import { useInfiniteQuery, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { ApiRequestError } from "@/components/papers/use-papers";

export type LabelPoolOut = components["schemas"]["LabelPoolOut"];
export type LabelPoolCreate = components["schemas"]["LabelPoolCreate"];
export type LabelPoolUpdate = components["schemas"]["LabelPoolUpdate"];
export type LabelOut = components["schemas"]["LabelOut"];
export type LabelCreate = components["schemas"]["LabelCreate"];
export type LabelUpdate = components["schemas"]["LabelUpdate"];
export type LabelDetail = components["schemas"]["LabelDetail"];
export type LabeledPaperOut = components["schemas"]["LabeledPaperOut"];
export type LabelListResponse = components["schemas"]["LabelListResponse"];
export type LabelPoolListResponse = components["schemas"]["LabelPoolListResponse"];
export type LabelPapersRequest = components["schemas"]["LabelPapersRequest"];
export type LabelPapersResponse = components["schemas"]["LabelPapersResponse"];
export type LabelCreatedBy = components["schemas"]["LabelCreatedBy"];
export type PaperLabelSource = components["schemas"]["PaperLabelSource"];
export type ClassificationBasis = components["schemas"]["ClassificationBasis"];
export type PaperListItem = components["schemas"]["PaperListItem"];

/** Page size for the label detail's papers (the API's maximum) and the recent feed. */
export const LABEL_PAPERS_PAGE_SIZE = 200;
export const RECENT_LABELS_PAGE_SIZE = 20;
/** The label page loads at most this many pages of papers on its own (2,000 papers). */
export const LABEL_PAPERS_MAX_PAGES = 10;

async function unwrap<T>(result: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await result;
  if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
  return data;
}

/** `GET /api/v1/label-pools` — all pools, active first then archived, each with its label count. */
export function useLabelPools(includeArchived = false) {
  return useQuery({
    // The shared `queryKeys.labels.pools()` is the prefix; the flag is part of the key so the
    // labels view and the admin view cache their own variant.
    queryKey: [...queryKeys.labels.pools(), { includeArchived }],
    queryFn: () =>
      unwrap<LabelPoolListResponse>(
        api.GET("/api/v1/label-pools", {
          params: { query: includeArchived ? { include_archived: true } : {} },
        }),
      ).then((r) => r.items),
  });
}

/**
 * The query of one pool's labels, shared by `usePoolLabels` and `usePoolsLabels`. Its own key
 * under `["labels"]` (so `label.created` refreshes it): it caches the `items` array, while the
 * paper page's pickers cache the whole response under `labels.list(poolId)`.
 */
function poolLabelsQuery(poolId: string, includeMerged: boolean) {
  return {
    queryKey: [...queryKeys.labels.all, "pool-labels", poolId, { includeMerged }] as const,
    queryFn: () =>
      unwrap<LabelListResponse>(
        api.GET("/api/v1/label-pools/{pool_id}/labels", {
          params: { path: { pool_id: poolId }, query: includeMerged ? { include_merged: true } : {} },
        }),
      ).then((r) => r.items),
  };
}

/**
 * `GET /api/v1/label-pools/{pool_id}/labels` — one pool's labels (counts, creator, aliases).
 * `includeMerged` also returns the labels merged into another one (the overview's "Show archived").
 */
export function usePoolLabels(
  poolId: string,
  { includeMerged = false, enabled = true }: { includeMerged?: boolean; enabled?: boolean } = {},
) {
  return useQuery({ ...poolLabelsQuery(poolId, includeMerged), enabled });
}

/**
 * The labels of several pools at once (the labels overview): one `usePoolLabels` query per pool,
 * sharing its cache entries, in the order of `poolIds`.
 */
export function usePoolsLabels(poolIds: readonly string[], { includeMerged = false }: { includeMerged?: boolean } = {}) {
  return useQueries({ queries: poolIds.map((poolId) => poolLabelsQuery(poolId, includeMerged)) });
}

/** `GET /api/v1/labels/recent` — the "recently created labels" feed, newest first (cursor). */
export function useRecentLabels() {
  return useInfiniteQuery({
    queryKey: queryKeys.labels.recent(),
    queryFn: ({ pageParam }) =>
      unwrap<LabelListResponse>(
        api.GET("/api/v1/labels/recent", {
          params: { query: { cursor: pageParam, limit: RECENT_LABELS_PAGE_SIZE } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

/**
 * `GET /api/v1/labels/{label_id}` — the label with its papers (cursor-paginated on `papers`),
 * each carrying source/confidence/rationale/basis. An infinite query so the label page can
 * load more papers; every loaded page feeds the citation-key lookup of the review page.
 */
export function useLabelDetail(labelId: string) {
  return useInfiniteQuery({
    queryKey: queryKeys.labels.detail(labelId),
    queryFn: ({ pageParam }) =>
      unwrap<LabelDetail>(
        api.GET("/api/v1/labels/{label_id}", {
          params: {
            path: { label_id: labelId },
            query: { cursor: pageParam, limit: LABEL_PAPERS_PAGE_SIZE },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

/** All papers of every loaded page of `useLabelDetail`, flattened, memoized on the loaded pages. */
export function useLabelDetailPapers(query: ReturnType<typeof useLabelDetail>): LabeledPaperOut[] {
  const pages = query.data?.pages;
  return useMemo(() => (pages ?? []).flatMap((page) => page.papers ?? []), [pages]);
}

/**
 * Loads the label's remaining pages of papers in the background (up to
 * `LABEL_PAPERS_MAX_PAGES`), so the papers list and the review's citation lookup are complete.
 */
export function useLoadAllLabelPapers(query: ReturnType<typeof useLabelDetail>): void {
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = query;
  const pages = query.data?.pages.length ?? 0;
  useEffect(() => {
    if (!hasNextPage || isFetchingNextPage || isFetchNextPageError || pages >= LABEL_PAPERS_MAX_PAGES) return;
    void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, isFetchNextPageError, pages, fetchNextPage]);
}

/**
 * One entry per paper of the label (`GET /labels/{id}` lists a paper once per source: an `llm`
 * and a `human` row can coexist, design §3): the LLM's confidence, rationale and basis, and what
 * the user did — added it by hand, or removed the LLM's label ("removed by you").
 */
export interface LabelPaperEntry {
  paper: PaperListItem;
  /** The LLM's labelling, when there is one. */
  llm: LabeledPaperOut | null;
  /** The user's row: an addition (`rejected = false`) or a removal (`rejected = true`). */
  human: LabeledPaperOut | null;
}

export function labelPaperEntries(rows: readonly LabeledPaperOut[]): LabelPaperEntry[] {
  const byPaper = new Map<string, LabelPaperEntry>();
  for (const row of rows) {
    const entry = byPaper.get(row.paper.id) ?? { paper: row.paper, llm: null, human: null };
    if (row.source === "human") entry.human = row;
    else entry.llm = row;
    byPaper.set(row.paper.id, entry);
  }
  return [...byPaper.values()];
}

/** Whether the user removed the label from the paper (it stays listed, last, as "removed by you"). */
export function isRemoved(entry: LabelPaperEntry): boolean {
  return entry.human?.rejected === true;
}

/** `POST /api/v1/labels` — create a label by hand in a pool (`created_by = user`). */
export function useCreateLabel() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelCreate) => unwrap<LabelOut>(api.POST("/api/v1/labels", { body })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/** `PATCH /api/v1/labels/{label_id}` — rename (old name becomes an alias) and/or describe. */
export function useUpdateLabel(labelId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelUpdate) =>
      unwrap<LabelOut>(
        api.PATCH("/api/v1/labels/{label_id}", { params: { path: { label_id: labelId } }, body }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/**
 * `POST /api/v1/labels/{label_id}/merge` — merge X into Y. Returns Y; the caller can navigate
 * to Y's page. Invalidates every labels query (X disappears, Y's counts/aliases change).
 */
export function useMergeLabel(labelId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (into: string) =>
      unwrap<LabelOut>(
        api.POST("/api/v1/labels/{label_id}/merge", {
          params: { path: { label_id: labelId } },
          body: { into },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/** `POST /api/v1/label-pools` — create a pool (admin); starts empty at version 1. */
export function useCreateLabelPool() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelPoolCreate) => unwrap<LabelPoolOut>(api.POST("/api/v1/label-pools", { body })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/**
 * `PATCH /api/v1/label-pools/{pool_id}` — edit a pool (admin). Changing description/guidance bumps
 * the pool version and marks its labellings stale (the UI warns about that before saving).
 */
export function useUpdateLabelPool(poolId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelPoolUpdate) =>
      unwrap<LabelPoolOut>(
        api.PATCH("/api/v1/label-pools/{pool_id}", { params: { path: { pool_id: poolId } }, body }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/** `POST /api/v1/label-pools/{pool_id}/archive` — archive a pool; labels and pages stay. */
export function useArchiveLabelPool(poolId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap<LabelPoolOut>(
        api.POST("/api/v1/label-pools/{pool_id}/archive", { params: { path: { pool_id: poolId } } }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
    },
  });
}

/**
 * `POST /api/v1/label-pools/{pool_id}/label-papers` — the labelling backfill (design §6.5c).
 * `estimate_only=true` returns the paper count + cost estimate; `estimate_only=false` enqueues
 * one `reprocess` queue item per paper restricted to the `label` sub-step.
 */
export function useLabelPoolPapers(poolId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelPapersRequest) =>
      unwrap<LabelPapersResponse>(
        api.POST("/api/v1/label-pools/{pool_id}/label-papers", {
          params: { path: { pool_id: poolId } },
          body,
        }),
      ),
    onSuccess: (response) => {
      if (!response.estimate_only) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
        void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      }
    },
  });
}
