/**
 * Data hooks for the library, paper and needs-PDF views (T10). Every HTTP call goes through
 * `api` from `@/lib/api` (CSRF + 401 handling) and every cache entry uses a key from
 * `@/lib/query-keys`, so the SSE stream in `useEvents()` refreshes these views live
 * (`paper.status` events invalidate `["papers"]`).
 */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type UseQueryOptions,
} from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export type PaperStatus = components["schemas"]["PaperStatus"];
export type PdfStatus = components["schemas"]["PdfStatus"];
export type SourceName = components["schemas"]["SourceName"];
export type ArtifactOut = components["schemas"]["ArtifactOut"];
export type ExternalIds = components["schemas"]["ExternalIds"];
export type PaperListItem = components["schemas"]["PaperListItem"];
export type PaperDetail = components["schemas"]["PaperDetail"];
export type PaperQueueStatus = components["schemas"]["PaperQueueStatus"];
export type CitationDirection = components["schemas"]["CitationDirection"];
export type CitationsResponse = components["schemas"]["CitationsResponse"];
export type PaperListResponse = components["schemas"]["PaperListResponse"];
export type PdfUploadResponse = components["schemas"]["PdfUploadResponse"];
export type AddPaperResponse = components["schemas"]["AddPaperResponse"];

/** Library page size; matches the API's default `limit`. */
export const PAPERS_PAGE_SIZE = 50;
/** Citations are listed in one page of the maximum size the API allows. */
export const CITATIONS_PAGE_SIZE = 200;

/** Filters of `GET /api/v1/papers`, as sent as query parameters. */
export interface LibraryFilters {
  status?: PaperStatus;
  pdf_status?: PdfStatus;
  is_seed?: boolean;
  year_from?: number;
  year_to?: number;
  q?: string;
}

/** Error thrown by the query/mutation functions below for any non-2xx API response. */
export class ApiRequestError extends Error {
  readonly status: number;

  constructor(error: unknown, status: number) {
    super(apiErrorMessage(error, status));
    this.name = "ApiRequestError";
    this.status = status;
  }
}

/** Human-readable message for an openapi-fetch `error` payload (FastAPI `detail`). */
export function apiErrorMessage(error: unknown, status = 0): string {
  if (error != null && typeof error === "object" && "detail" in error) {
    const detail = (error as { detail: unknown }).detail;
    if (typeof detail === "string" && detail !== "") return detail;
    if (Array.isArray(detail)) {
      const messages = detail.map((item) =>
        item != null && typeof item === "object" && "msg" in item
          ? String((item as { msg: unknown }).msg)
          : String(item),
      );
      if (messages.length > 0) return messages.join("; ");
    }
  }
  return status > 0 ? `Request failed (HTTP ${status}).` : "Request failed.";
}

async function unwrap<T>(result: Promise<{
  data?: T;
  error?: unknown;
  response: Response;
}>): Promise<T> {
  const { data, error, response } = await result;
  if (error !== undefined || data === undefined) throw new ApiRequestError(error, response.status);
  return data;
}

/**
 * Cursor-paginated library list (`GET /api/v1/papers`). An infinite query: every loaded page
 * lives under `queryKeys.papers.list(filters)`, so invalidating `["papers", "list"]` refreshes
 * all of them at once.
 */
export function usePaperList(filters: LibraryFilters) {
  return useInfiniteQuery({
    queryKey: queryKeys.papers.list({ ...filters, limit: PAPERS_PAGE_SIZE }),
    queryFn: ({ pageParam }) =>
      unwrap<PaperListResponse>(
        api.GET("/api/v1/papers", {
          params: { query: { ...filters, cursor: pageParam, limit: PAPERS_PAGE_SIZE } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
  });
}

/** `GET /api/v1/papers/{paper_id}` — the paper page. */
export function usePaper(paperId: string) {
  return useQuery({
    queryKey: queryKeys.papers.detail(paperId),
    queryFn: () =>
      unwrap<PaperDetail>(
        api.GET("/api/v1/papers/{paper_id}", { params: { path: { paper_id: paperId } } }),
      ),
  });
}

/** `GET /api/v1/papers/{paper_id}/citations?direction=out|in`. */
export function useCitations(paperId: string, direction: CitationDirection) {
  return useQuery({
    queryKey: queryKeys.papers.citations(paperId, direction),
    queryFn: () =>
      unwrap<CitationsResponse>(
        api.GET("/api/v1/papers/{paper_id}/citations", {
          params: {
            path: { paper_id: paperId },
            query: { direction, limit: CITATIONS_PAGE_SIZE },
          },
        }),
      ),
  });
}

/**
 * Query options for the number of in-library papers citing `paperId` (`direction=in` edges —
 * `citing` is always a library paper). Used by the needs-PDF page to sort by that count; the
 * count is capped at one page (`CITATIONS_PAGE_SIZE`).
 */
export function inLibraryCitingCountOptions(paperId: string): UseQueryOptions<number> {
  return {
    queryKey: queryKeys.papers.citations(paperId, "in"),
    queryFn: async () => {
      const response = await unwrap<CitationsResponse>(
        api.GET("/api/v1/papers/{paper_id}/citations", {
          params: {
            path: { paper_id: paperId },
            query: { direction: "in", limit: CITATIONS_PAGE_SIZE },
          },
        }),
      );
      return response.items.length;
    },
    staleTime: 60_000,
  };
}

/** `POST /api/v1/papers` — paste an identifier; adds a seed or returns the existing paper. */
export function useAddPaper() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (identifier: string): Promise<AddPaperResponse> =>
      unwrap<AddPaperResponse>(api.POST("/api/v1/papers", { body: { identifier } })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.lists() });
    },
  });
}

/**
 * `POST /api/v1/papers/{paper_id}/pdf` (multipart). The generated schema types the multipart
 * field as `string`, but at runtime openapi-fetch passes a `FormData` body straight through and
 * the browser sets the content type, so the `FormData` is cast to the generated body type.
 */
export function useUploadPdf(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (file: File) => {
      const form = new FormData();
      form.append("file", file, file.name);
      return unwrap<PdfUploadResponse>(
        api.POST("/api/v1/papers/{paper_id}/pdf", {
          params: { path: { paper_id: paperId } },
          body: form as unknown as { file: string },
        }),
      );
    },
    onSuccess: () => {
      // The paper's status/artifacts change and a `resume_after_pdf` item is enqueued.
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}
