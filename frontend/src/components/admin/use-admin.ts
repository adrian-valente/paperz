/**
 * Data layer for the admin pages (T25): taxonomy (paper types, citation types), prompt
 * templates with versions, models per LLM task, LLM usage, and bulk reprocess.
 *
 * Every HTTP call goes through the auth-aware generated client `api` from `@/lib/api` and every
 * cache entry uses a key from `adminKeys` below. The keys live here instead of `lib/query-keys.ts`
 * because that file is shared; they follow the same prefix convention (`["admin", ...]`), so the
 * integrator can move them into `queryKeys` at merge time.
 *
 * Contract (T19 stubs, implemented by T22): `PUT` on a taxonomy key or prompt task creates
 * `version + 1` and activates it; `POST .../activate {version}` re-activates an older version.
 * The taxonomy list endpoints return the *active* version per key only, so versions created
 * during this session are kept client-side under `adminKeys.savedVersions(...)` and merged into
 * the history shown by the editors.
 */

import { useEffect } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export type PaperTypeOut = components["schemas"]["PaperTypeOut"];
export type PaperTypeUpdate = components["schemas"]["PaperTypeUpdate"];
export type CitationTypeOut = components["schemas"]["CitationTypeOut"];
export type CitationTypeUpdate = components["schemas"]["CitationTypeUpdate"];
export type PromptTemplateOut = components["schemas"]["PromptTemplateOut"];
export type PromptTemplateUpdate = components["schemas"]["PromptTemplateUpdate"];
export type LlmTask = components["schemas"]["LlmTask"];
export type LlmModelsOut = components["schemas"]["LlmModelsOut"];
export type ModelUpdate = components["schemas"]["ModelUpdate"];
export type UsageGroupBy = components["schemas"]["UsageGroupBy"];
export type UsageResponse = components["schemas"]["UsageResponse"];
export type ReprocessFilter = components["schemas"]["ReprocessFilter"];
export type ReprocessEstimate = components["schemas"]["ReprocessEstimate"];
export type BulkReprocessResponse = components["schemas"]["BulkReprocessResponse"];

/** Query-key factories for the admin area (`["admin", ...]`), mirroring `lib/query-keys.ts`. */
export const adminKeys = {
  all: ["admin"] as const,
  paperTypes: () => ["admin", "taxonomy", "paper-types"] as const,
  citationTypes: () => ["admin", "taxonomy", "citation-types"] as const,
  /** Versions of one taxonomy key created by `PUT` during this session (the API lists only the active one). */
  savedVersions: (kind: "paper-types" | "citation-types", key: string) =>
    ["admin", "taxonomy", kind, key, "saved-versions"] as const,
  prompts: () => ["admin", "prompts"] as const,
  promptVersions: (task: LlmTask) => ["admin", "prompts", task, "versions"] as const,
  models: () => ["admin", "models"] as const,
  usage: (params: { group_by: UsageGroupBy; from: string | null; to: string | null }) =>
    ["admin", "usage", params] as const,
};

/** Error thrown for any non-2xx admin API response; `status` lets pages detect 403 (not allowed). */
export class AdminApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "AdminApiError";
    this.status = status;
  }
}

/** True when the error is the API answering 403 on an admin route (non-admin user). */
export function isForbidden(error: unknown): boolean {
  return error instanceof AdminApiError && error.status === 403;
}

/** Human-readable message for an openapi-fetch `error` payload (FastAPI `detail`). */
export function apiErrorMessage(error: unknown, fallback: string): string {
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
  return fallback;
}

async function unwrap<T>(result: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await result;
  if (error !== undefined || data === undefined) {
    throw new AdminApiError(apiErrorMessage(error, `Request failed (HTTP ${response.status}).`), response.status);
  }
  return data;
}

// --------------------------------------------------------------------------- taxonomy

export function usePaperTypes() {
  return useQuery({
    queryKey: adminKeys.paperTypes(),
    queryFn: () =>
      unwrap<components["schemas"]["PaperTypeListResponse"]>(
        api.GET("/api/v1/admin/taxonomy/paper-types"),
      ).then((r) => r.items),
  });
}

export function useCitationTypes() {
  return useQuery({
    queryKey: adminKeys.citationTypes(),
    queryFn: () =>
      unwrap<components["schemas"]["CitationTypeListResponse"]>(
        api.GET("/api/v1/admin/taxonomy/citation-types"),
      ).then((r) => r.items),
  });
}

/** Remember a version created by `PUT` (the list endpoints return active versions only). */
function rememberSavedVersion<T extends PaperTypeOut | CitationTypeOut>(
  queryClient: ReturnType<typeof useQueryClient>,
  kind: "paper-types" | "citation-types",
  key: string,
  saved: T,
): void {
  queryClient.setQueryData<T[]>(adminKeys.savedVersions(kind, key), (old) => [
    ...(old ?? []).filter((v) => v.version !== saved.version),
    saved,
  ]);
}

/** `PUT /admin/taxonomy/paper-types/{key}` — creates `version + 1` (active) and marks outputs stale. */
export function useSavePaperType(key: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: PaperTypeUpdate) =>
      unwrap<PaperTypeOut>(
        api.PUT("/api/v1/admin/taxonomy/paper-types/{key}", { params: { path: { key } }, body }),
      ),
    onSuccess: (saved) => {
      rememberSavedVersion(queryClient, "paper-types", key, saved);
      void queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

/** `PUT /admin/taxonomy/citation-types/{key}` — creates `version + 1` (active) and marks outputs stale. */
export function useSaveCitationType(key: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: CitationTypeUpdate) =>
      unwrap<CitationTypeOut>(
        api.PUT("/api/v1/admin/taxonomy/citation-types/{key}", { params: { path: { key } }, body }),
      ),
    onSuccess: (saved) => {
      rememberSavedVersion(queryClient, "citation-types", key, saved);
      void queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

/** `POST /admin/taxonomy/paper-types/{key}/activate` — make `version` the active one. */
export function useActivatePaperType(key: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (version: number) =>
      unwrap<PaperTypeOut>(
        api.POST("/api/v1/admin/taxonomy/paper-types/{key}/activate", {
          params: { path: { key } },
          body: { version },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

/** `POST /admin/taxonomy/citation-types/{key}/activate` — make `version` the active one. */
export function useActivateCitationType(key: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (version: number) =>
      unwrap<CitationTypeOut>(
        api.POST("/api/v1/admin/taxonomy/citation-types/{key}/activate", {
          params: { path: { key } },
          body: { version },
        }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adminKeys.all });
    },
  });
}

/**
 * Seed the per-key version cache with the versions the list endpoints return (the active one),
 * so the history keeps showing older versions after a save makes a newer version active.
 */
export function useSeedTaxonomyVersions<T extends PaperTypeOut | CitationTypeOut>(
  kind: "paper-types" | "citation-types",
  items: T[] | undefined,
): void {
  const queryClient = useQueryClient();
  const serialized = JSON.stringify(items?.map((i) => [i.key, i.version]) ?? []);
  useEffect(() => {
    for (const item of items ?? []) {
      queryClient.setQueryData<T[]>(adminKeys.savedVersions(kind, item.key), (old) =>
        old?.some((v) => v.version === item.version) ? old : [...(old ?? []), item],
      );
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [kind, serialized, queryClient]);
}

/**
 * Versions of one taxonomy key known to the UI, newest first: everything the list returned plus
 * every version this session created through `PUT` (the list endpoint returns active versions
 * only, so `useSeedTaxonomyVersions` keeps the history stable across saves).
 */
export function useTaxonomyVersions<T extends PaperTypeOut | CitationTypeOut>(
  kind: "paper-types" | "citation-types",
  active: T | undefined,
): T[] {
  const key = active?.key ?? "";
  // Cache-only query: populated via setQueryData by the seed hook and the save mutation.
  const saved =
    useQuery<T[]>({
      queryKey: adminKeys.savedVersions(kind, key),
      queryFn: () => Promise.resolve([] as T[]),
      enabled: false,
      initialData: [],
    }).data ?? [];
  const all = saved.length > 0 ? saved : active != null ? [active] : [];
  return [...all].sort((a, b) => b.version - a.version);
}

// --------------------------------------------------------------------------- prompts

/** `GET /admin/prompts` — the active template of every task that has one. */
export function usePrompts() {
  return useQuery({
    queryKey: adminKeys.prompts(),
    queryFn: () =>
      unwrap<components["schemas"]["PromptTemplateListResponse"]>(api.GET("/api/v1/admin/prompts")).then(
        (r) => r.items,
      ),
  });
}

/** `GET /admin/prompts/{task}/versions` — all versions of one task's template, newest first. */
export function usePromptVersions(task: LlmTask | null) {
  return useQuery({
    queryKey: adminKeys.promptVersions(task ?? ("" as LlmTask)),
    enabled: task != null,
    queryFn: () =>
      unwrap<components["schemas"]["PromptVersionListResponse"]>(
        api.GET("/api/v1/admin/prompts/{task}/versions", { params: { path: { task: task as LlmTask } } }),
      ).then((r) => r.items),
  });
}

/** `PUT /admin/prompts/{task}` — creates `version + 1` of the template, active, and marks outputs stale. */
export function useSavePrompt(task: LlmTask) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: PromptTemplateUpdate) =>
      unwrap<PromptTemplateOut>(
        api.PUT("/api/v1/admin/prompts/{task}", { params: { path: { task } }, body }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adminKeys.prompts() });
      void queryClient.invalidateQueries({ queryKey: adminKeys.promptVersions(task) });
    },
  });
}

/** `POST /admin/prompts/{task}/activate` — re-activate an older version. */
export function useActivatePrompt(task: LlmTask) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (version: number) =>
      unwrap<PromptTemplateOut>(
        api.POST("/api/v1/admin/prompts/{task}/activate", { params: { path: { task } }, body: { version } }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adminKeys.prompts() });
      void queryClient.invalidateQueries({ queryKey: adminKeys.promptVersions(task) });
    },
  });
}

// --------------------------------------------------------------------------- models per task

/** `GET /admin/models` — the model id per LLM task. */
export function useModels() {
  return useQuery({
    queryKey: adminKeys.models(),
    queryFn: () => unwrap<LlmModelsOut>(api.GET("/api/v1/admin/models")),
  });
}

/** `PUT /admin/models/{task}` — set the model for one task. */
export function useSaveModel() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ task, body }: { task: LlmTask; body: ModelUpdate }) =>
      unwrap<components["schemas"]["ModelOut"]>(
        api.PUT("/api/v1/admin/models/{task}", { params: { path: { task } }, body }),
      ),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: adminKeys.models() });
    },
  });
}

/**
 * Warnings attached to `GET /admin/models`, if the API returns any (e.g. a model id LiteLLM does
 * not know, or a price-table miss). The T19 contract types only `models`, so the field is read
 * defensively; T22 can start returning it without a frontend change.
 */
export function modelWarnings(data: LlmModelsOut | undefined): string[] {
  if (data == null) return [];
  const extra = data as LlmModelsOut & { warnings?: unknown };
  if (Array.isArray(extra.warnings)) return extra.warnings.map(String);
  return [];
}

// --------------------------------------------------------------------------- usage

export interface UsageQuery {
  group_by: UsageGroupBy;
  /** Inclusive lower bound, ISO date (`YYYY-MM-DD`) or null. */
  from: string | null;
  /** Exclusive upper bound, ISO date or null. */
  to: string | null;
}

/** `GET /admin/usage?group_by=task|model|day&from=&to=`. */
export function useUsage(query: UsageQuery) {
  return useQuery({
    queryKey: adminKeys.usage(query),
    queryFn: () =>
      unwrap<UsageResponse>(
        api.GET("/api/v1/admin/usage", {
          params: {
            query: {
              group_by: query.group_by,
              from: query.from,
              to: query.to,
            },
          },
        }),
      ),
  });
}

// --------------------------------------------------------------------------- bulk reprocess

/** `POST /admin/reprocess/estimate` — papers matched, estimated cost and how it was computed. */
export function useEstimateReprocess() {
  return useMutation({
    mutationFn: (body: { filter: ReprocessFilter }) =>
      unwrap<ReprocessEstimate>(api.POST("/api/v1/admin/reprocess/estimate", { body })),
  });
}

/** `POST /admin/reprocess` — enqueue the matching papers as `reprocess` queue items (priority 80). */
export function useBulkReprocess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { filter: ReprocessFilter }) =>
      unwrap<BulkReprocessResponse>(api.POST("/api/v1/admin/reprocess", { body })),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.all });
    },
  });
}
