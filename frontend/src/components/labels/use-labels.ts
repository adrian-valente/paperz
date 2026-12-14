/**
 * Data hooks for the label vocabulary and the recently-created feed (design §4.5/§9.5). Every
 * HTTP call goes through `api` from `@/lib/api` and every cache entry uses a key from
 * `@/lib/query-keys`, so the SSE stream (`label.created` invalidates `["labels"]`) refreshes
 * these views live.
 *
 * The vocabulary is one flat list: `GET /labels?q=&sort=usage|name` (offset-paginated, `total`
 * is the whole filtered set). The pickers and the sidebar share `useVocabulary` (one page of 200,
 * busiest first); the overview pages through `useLabels`.
 */

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";
import { unwrap } from "@/components/papers/use-papers";

export type LabelOut = components["schemas"]["LabelOut"];
type LabelCreate = components["schemas"]["LabelCreate"];
type LabelUpdate = components["schemas"]["LabelUpdate"];
type LabelDetail = components["schemas"]["LabelDetail"];
type LabeledPaperOut = components["schemas"]["LabeledPaperOut"];
type LabelListResponse = components["schemas"]["LabelListResponse"];
type LabelPapersRequest = components["schemas"]["LabelPapersRequest"];
export type LabelPapersResponse = components["schemas"]["LabelPapersResponse"];
type LabellingStatus = components["schemas"]["LabellingStatus"];
type LabellingUpdate = components["schemas"]["LabellingUpdate"];
type PaperListItem = components["schemas"]["PaperListItem"];

export type LabelSort = "usage" | "name";

/** The overview's page size for `GET /labels` (the API's default `limit`). */
const LABELS_PAGE_SIZE = 50;
/** The pickers' and sidebar's one page of the vocabulary (the API's maximum `limit`). */
const VOCABULARY_PAGE_SIZE = 200;
/** Page size for the label detail's papers (the API's maximum) and the recent feed. */
const LABEL_PAPERS_PAGE_SIZE = 200;
const RECENT_LABELS_PAGE_SIZE = 20;
/** The label page loads at most this many pages of papers on its own (2,000 papers). */
const LABEL_PAPERS_MAX_PAGES = 10;

export interface LabelsListParams {
  /** Case-insensitive substring of a label name or alias. */
  q?: string;
  /** `usage` (paper count desc, then name) or `name` (A to Z). */
  sort?: LabelSort;
}

/** The list params as a query-key record (the key must be a plain object). */
function listKey(params: LabelsListParams): Record<string, unknown> {
  return { q: params.q ?? "", sort: params.sort ?? "name" };
}

/**
 * `GET /api/v1/labels` — the whole vocabulary, filtered by `q` and ordered by `sort`,
 * offset-paginated (an infinite query: `pageParam` is the offset). Used by the labels overview,
 * which loads more pages as the windowed list scrolls.
 */
export function useLabels(params: LabelsListParams) {
  return useInfiniteQuery({
    queryKey: queryKeys.labels.list(listKey(params)),
    queryFn: ({ pageParam }) =>
      unwrap<LabelListResponse>(
        api.GET("/api/v1/labels", {
          params: {
            query: {
              q: params.q === "" ? undefined : params.q,
              sort: params.sort,
              limit: LABELS_PAGE_SIZE,
              offset: pageParam,
            },
          },
        }),
      ),
    initialPageParam: 0,
    getNextPageParam: (lastPage, _allPages, lastPageParam) =>
      lastPageParam + LABELS_PAGE_SIZE < lastPage.total ? lastPageParam + LABELS_PAGE_SIZE : undefined,
  });
}

/** Every label of the loaded pages of `useLabels`, flattened. */
export function useLabelsItems(query: ReturnType<typeof useLabels>): LabelOut[] {
  const pages = query.data?.pages;
  return useMemo(() => (pages ?? []).flatMap((page) => page.items), [pages]);
}

/**
 * `GET /api/v1/labels?sort=usage&limit=200` — the whole vocabulary (one page, busiest first, plus
 * `total`), for the sidebar and the pickers, which filter it client-side by name and alias.
 * Cached under `["labels"]` (with its own suffix), so `label.created` refreshes it.
 */
export function useVocabulary({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: [...queryKeys.labels.all, "vocabulary"] as const,
    queryFn: () =>
      unwrap<LabelListResponse>(
        api.GET("/api/v1/labels", {
          params: { query: { sort: "usage", limit: VOCABULARY_PAGE_SIZE } },
        }),
      ).then((r) => ({ ...r, items: r.items.filter((label) => label.merged_into == null) })),
    enabled,
  });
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

/** `POST /api/v1/labels` — create a label by hand in the vocabulary (`created_by = user`). */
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
 * `POST /api/v1/labels/{label_id}/merge` — merge X into Y (any two labels of the vocabulary).
 * Returns Y; the caller can navigate to Y's page. Invalidates every labels query (X disappears,
 * Y's counts/aliases change).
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

/** `GET /api/v1/labelling` — the guidance, the per-paper budget, the version and the library's labelling coverage. */
export function useLabelling() {
  return useQuery({
    queryKey: queryKeys.labelling(),
    queryFn: () => unwrap<LabellingStatus>(api.GET("/api/v1/labelling")),
  });
}

/**
 * `PATCH /api/v1/labelling` — edit the guidance and/or the budget. `version` bumps only when a
 * value really changed (which marks every labelling stale).
 */
export function useUpdateLabelling() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabellingUpdate) => unwrap<LabellingStatus>(api.PATCH("/api/v1/labelling", { body })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.labelling() });
    },
  });
}

/**
 * `POST /api/v1/labelling/label-papers` — the labelling backfill (design §6.5c).
 * `estimate_only=true` returns the paper count + cost estimate; `estimate_only=false` enqueues
 * one `reprocess` queue item per paper restricted to the `label` sub-step.
 */
export function useLabelPapers() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: LabelPapersRequest) =>
      unwrap<LabelPapersResponse>(api.POST("/api/v1/labelling/label-papers", { body })),
    onSuccess: (response) => {
      if (!response.estimate_only) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
        void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
        void queryClient.invalidateQueries({ queryKey: queryKeys.labelling() });
      }
    },
  });
}
