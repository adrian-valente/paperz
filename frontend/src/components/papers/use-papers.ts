/**
 * Data hooks for the library, paper and needs-PDF views. Every HTTP call goes through
 * `api` from `@/lib/api` (CSRF + 401 handling) and every cache entry uses a key from
 * `@/lib/query-keys`, so the SSE stream in `useEvents()` refreshes these views live
 * (`paper.status` events invalidate `["papers"]`).
 */

import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export type PaperStatus = components["schemas"]["PaperStatus"];
export type PdfStatus = components["schemas"]["PdfStatus"];
export type SourceName = components["schemas"]["SourceName"];
export type ArtifactOut = components["schemas"]["ArtifactOut"];
export type ArtifactKind = components["schemas"]["ArtifactKind"];
export type ExternalIds = components["schemas"]["ExternalIds"];
export type PaperListItem = components["schemas"]["PaperListItem"];
export type PaperDetail = components["schemas"]["PaperDetail"];
export type PaperQueueStatus = components["schemas"]["PaperQueueStatus"];
export type CitationDirection = components["schemas"]["CitationDirection"];
export type CitationsResponse = components["schemas"]["CitationsResponse"];
export type CitationEdge = components["schemas"]["CitationEdge"];
export type CitationTypeAssignment = components["schemas"]["CitationTypeAssignment"];
type CitationPatchRequest = components["schemas"]["CitationPatchRequest"];
export type PaperListResponse = components["schemas"]["PaperListResponse"];
type PdfUploadResponse = components["schemas"]["PdfUploadResponse"];
export type AddPaperResponse = components["schemas"]["AddPaperResponse"];
export type PaperClassificationOut = components["schemas"]["PaperClassificationOut"];
export type TypeRef = components["schemas"]["TypeRef"];
export type SummaryOut = components["schemas"]["SummaryOut"];
export type SummaryFieldOut = components["schemas"]["SummaryFieldOut"];
export type AnalysisStatus = components["schemas"]["AnalysisStatus"];
export type AnalysisOutputOut = components["schemas"]["AnalysisOutputOut"];
export type StepName = components["schemas"]["StepName"];
type PaperPatchRequest = components["schemas"]["PaperPatchRequest"];
type ReprocessRequest = components["schemas"]["ReprocessRequest"];
type AddToLibraryResponse = components["schemas"]["AddToLibraryResponse"];
export type PaperDeletionImpact = components["schemas"]["PaperDeletionImpact"];

/** Library page size; matches the API's default `limit`. */
const PAPERS_PAGE_SIZE = 50;
/** Citations are listed in one page of the maximum size the API allows. */
export const CITATIONS_PAGE_SIZE = 200;

/** Filters of `GET /api/v1/papers`, as sent as query parameters. The Library view sends
 * `q` (the free-form search: title, author, year, effective label), `type`,
 * `label_id` and the year range; the list is library-only server-side. The
 * `status` / `pdf_status` / `pool_id` parameters stay for other callers
 * (the Needs-PDF page uses `status=needs_pdf`). */
export interface LibraryFilters {
  status?: PaperStatus;
  pdf_status?: PdfStatus;
  year_from?: number;
  year_to?: number;
  /** The free-form search — every term must match the title, an author, the year or an
   * effective label's name/alias (server-side; see `paperz.library.query`). */
  q?: string;
  /** Only papers carrying this label. */
  label_id?: string;
  /** Only papers carrying a label of this pool. */
  pool_id?: string;
  /** Only papers whose effective primary type has this key. */
  type?: string;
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

/** Unwrap an openapi-fetch result, throwing {@link ApiRequestError} on any non-2xx response. */
export async function unwrap<T>(result: Promise<{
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
 * all of them at once. `keepPreviousData`: while the pages of new filters load, the previous
 * filters' pages stand in (`isPlaceholderData`), so changing a filter never blanks the list.
 * `pageSize`: rows per request (the API allows up to 200).
 *
 * List rows carry `citing_count` (how many in-library papers cite the paper), computed by
 * `GET /api/v1/papers` in one query, so pages like needs-PDF sort by it directly instead of
 * issuing one `citations?direction=in` query per row.
 */
export function usePaperList(
  filters: LibraryFilters,
  {
    keepPreviousData: keepPrevious = false,
    pageSize = PAPERS_PAGE_SIZE,
  }: { keepPreviousData?: boolean; pageSize?: number } = {},
) {
  return useInfiniteQuery({
    placeholderData: keepPrevious ? keepPreviousData : undefined,
    queryKey: queryKeys.papers.list({ ...filters, limit: pageSize }),
    queryFn: ({ pageParam }) =>
      unwrap<PaperListResponse>(
        api.GET("/api/v1/papers", {
          params: { query: { ...filters, cursor: pageParam, limit: pageSize } },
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

/** `POST /api/v1/papers` — paste an identifier; adds the paper to the library or returns the existing one. */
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

/**
 * `PATCH /api/v1/papers/{paper_id}` — the human paper-type override (design §11). The response
 * is the updated paper detail, so it is written straight into the detail cache; the library
 * lists are invalidated too (their `primary_type` column changes).
 */
export function usePatchPaper(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: PaperPatchRequest): Promise<PaperDetail> =>
      unwrap<PaperDetail>(
        api.PATCH("/api/v1/papers/{paper_id}", {
          params: { path: { paper_id: paperId } },
          body,
        }),
      ),
    onSuccess: (paper) => {
      queryClient.setQueryData(queryKeys.papers.detail(paperId), paper);
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.lists() });
    },
  });
}

/**
 * `POST /api/v1/papers/{paper_id}/reprocess` — re-run pipeline steps for one paper (design §11).
 * `steps: null` (or an empty body) means all steps. The response is the updated detail with the
 * new `reprocess` queue item, which the Processing row then shows live.
 */
export function useReprocessPaper(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: ReprocessRequest): Promise<PaperDetail> =>
      unwrap<PaperDetail>(
        api.POST("/api/v1/papers/{paper_id}/reprocess", {
          params: { path: { paper_id: paperId } },
          body,
        }),
      ),
    onSuccess: (paper) => {
      queryClient.setQueryData(queryKeys.papers.detail(paperId), paper);
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}

/**
 * `POST /api/v1/papers/{paper_id}/library` — "Add to library": the paper becomes a library
 * paper and is processed like a paper you add. The response's
 * detail goes straight into the detail cache (the page switches to the library paper view in
 * place), every `["papers"]` query is invalidated (the library lists and the sidebar's counts
 * change), the queue (a process item may start) and the graph (the node is no longer a
 * reference) refresh too.
 */
export function useAddToLibrary(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<AddToLibraryResponse> =>
      unwrap<AddToLibraryResponse>(
        api.POST("/api/v1/papers/{paper_id}/library", { params: { path: { paper_id: paperId } } }),
      ),
    onSuccess: ({ paper }) => {
      queryClient.setQueryData(queryKeys.papers.detail(paperId), paper);
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
      // The graph's reference nodes become library nodes.
      void queryClient.invalidateQueries({ queryKey: ["graph"] });
    },
  });
}

/**
 * `GET /api/v1/papers/{paper_id}/deletion-impact` — what deleting the paper would lose (the
 * confirm dialog's content). Loaded when the dialog opens (`enabled`); behind a skeleton line
 * while pending.
 */
export function useDeletionImpact(paperId: string, enabled: boolean) {
  return useQuery({
    queryKey: queryKeys.papers.deletionImpact(paperId),
    enabled,
    queryFn: () =>
      unwrap<PaperDeletionImpact>(
        api.GET("/api/v1/papers/{paper_id}/deletion-impact", {
          params: { path: { paper_id: paperId } },
        }),
      ),
  });
}

/**
 * `DELETE /api/v1/papers/{paper_id}` — delete a library paper (204, no body). On success the
 * paper's own queries (detail, citations, note, annotations, impact) are removed from the cache
 * and the library lists, counts, labels, graph and queue are invalidated; the caller navigates
 * and toasts.
 */
export function useDeletePaper(paperId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (): Promise<void> => {
      const { error, response } = await api.DELETE("/api/v1/papers/{paper_id}", {
        params: { path: { paper_id: paperId } },
      });
      if (response.status !== 204 || error !== undefined) {
        throw new ApiRequestError(error, response.status);
      }
    },
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: queryKeys.papers.detail(paperId) });
      queryClient.removeQueries({ queryKey: ["papers", "citations", paperId] });
      queryClient.removeQueries({ queryKey: queryKeys.papers.notes(paperId) });
      queryClient.removeQueries({ queryKey: queryKeys.papers.deletionImpact(paperId) });
      queryClient.removeQueries({ queryKey: queryKeys.annotations.paper(paperId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.lists() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.counts() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.labels.all });
      void queryClient.invalidateQueries({ queryKey: ["graph"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}

/**
 * `PATCH /api/v1/citations/{citation_id}` — the human citation-type override of one edge
 * (design §11). Every `["papers", "citations", …]` query is invalidated, so both the
 * references and the cited-by lists of every open paper page refresh.
 */
export function usePatchCitation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      citationId,
      body,
    }: {
      citationId: string;
      body: CitationPatchRequest;
    }): Promise<CitationEdge> =>
      unwrap<CitationEdge>(
        api.PATCH("/api/v1/citations/{citation_id}", {
          params: { path: { citation_id: citationId } },
          body,
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["papers", "citations"] });
    },
  });
}

/**
 * The paper detail from the cache only — `enabled: false`, so it never fires a request of its
 * own; it subscribes to the detail query the paper page owns. Used by the library rows' stale
 * dot: a row shows stale once its detail is in the cache (visited page).
 */
export function useCachedPaperDetail(paperId: string) {
  return useQuery({
    queryKey: queryKeys.papers.detail(paperId),
    queryFn: () =>
      unwrap<PaperDetail>(
        api.GET("/api/v1/papers/{paper_id}", { params: { path: { paper_id: paperId } } }),
      ),
    enabled: false,
    staleTime: Infinity,
  });
}

/** Whether a paper detail marks its analysis outputs stale (status, classification, summary or
 * any per-output entry of `analysis_outputs`). */
export function isAnalysisStale(detail: PaperDetail | null | undefined): boolean {
  if (detail == null) return false;
  return (
    detail.analysis_status === "stale" ||
    detail.classification?.stale === true ||
    detail.summary?.stale === true ||
    (detail.analysis_outputs ?? []).some((output) => output.stale)
  );
}
