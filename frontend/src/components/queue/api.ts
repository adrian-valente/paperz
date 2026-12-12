/**
 * Data layer for the queue view. All HTTP goes through the auth-aware generated client
 * `@/lib/api` (never `@/api/client` directly) and all cache keys come from `@/lib/query-keys`,
 * so `useEvents()` keeps the view live via SSE invalidation — there is deliberately no
 * polling (`refetchInterval` is never set).
 *
 * Semantics (design §6.7/§11):
 * - run next (the UI's "bump") → `PATCH /queue/items/{id}` with `{priority}` above everything
 *   else, so the item is claimed next;
 * - drop an item        → `PATCH` with `{state: "cancelled"}`;
 * - retry a failed item → `PATCH` with an empty body (re-enqueue at the original priority);
 * - pause/resume        → `POST /queue/pause` (optional reason) / `POST /queue/resume`.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import type { components } from "@/api/schema";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/query-keys";

export type QueueOverview = components["schemas"]["QueueOverview"];
export type QueueItemView = components["schemas"]["QueueItemView"];
export type QueueItemPatch = components["schemas"]["QueueItemPatch"];
export type QueueItemState = components["schemas"]["QueueItemState"];

/** Turn an openapi-fetch error body into a displayable message. */
function errorMessage(error: unknown, fallback: string): string {
  if (typeof error === "object" && error !== null) {
    const detail = (error as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      const first = detail[0] as { msg?: unknown } | undefined;
      if (first !== undefined && typeof first.msg === "string") return first.msg;
    }
  }
  return fallback;
}

async function fetchQueueOverview(): Promise<QueueOverview> {
  const { data, error } = await api.GET("/api/v1/queue");
  if (error !== undefined || data === undefined) {
    throw new Error(errorMessage(error, "Could not load the queue."));
  }
  return data;
}

/** `GET /queue` — keyed `queryKeys.queue()`, invalidated by every queue SSE event. */
export function useQueueOverview() {
  return useQuery({ queryKey: queryKeys.queue(), queryFn: fetchQueueOverview });
}

/** What the sidebar's Activity entry needs from the queue: is it working? */
interface QueueActivity {
  /** An item is running (the live ring turns). */
  busy: boolean;
  paused: boolean;
}

function selectActivity(overview: QueueOverview): QueueActivity {
  const running = overview.running != null || (overview.counts?.by_state?.running ?? 0) > 0;
  return { busy: running, paused: overview.paused };
}

/**
 * The queue's activity from the same `GET /queue` cache entry as the Activity page (so SSE
 * keeps it live); the selection only changes when `busy`/`paused` change, so the sidebar does
 * not re-render on every queue event.
 */
export function useQueueActivity() {
  return useQuery({ queryKey: queryKeys.queue(), queryFn: fetchQueueOverview, select: selectActivity });
}

/**
 * Paused sources (open circuit breakers) as embedded in the queue overview. Keyed under
 * `queryKeys.sources()` so `source.paused` events refetch it; it shares the `GET /queue`
 * fetch with {@link useQueueOverview} but lives under the sources prefix.
 */
export function usePausedSources() {
  return useQuery({
    queryKey: [...queryKeys.sources(), "paused-from-queue"],
    queryFn: async () => (await fetchQueueOverview()).paused_sources ?? [],
  });
}

/** Pause the queue, optionally with a reason. The response is the new overview. */
export function usePauseQueue() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (reason: string | null) => {
      const { data, error } = await api.POST("/api/v1/queue/pause", { body: { reason } });
      if (error !== undefined || data === undefined) {
        throw new Error(errorMessage(error, "Could not pause the queue."));
      }
      return data;
    },
    onSuccess: (overview) => {
      queryClient.setQueryData(queryKeys.queue(), overview);
    },
  });
}

/** Resume the queue. The response is the new overview. */
export function useResumeQueue() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error } = await api.POST("/api/v1/queue/resume");
      if (error !== undefined || data === undefined) {
        throw new Error(errorMessage(error, "Could not resume the queue."));
      }
      return data;
    },
    onSuccess: (overview) => {
      queryClient.setQueryData(queryKeys.queue(), overview);
    },
  });
}

interface PatchQueueItemArgs {
  itemId: string;
  patch: QueueItemPatch;
}

/**
 * `PATCH /queue/items/{id}`: run next (`{priority}` — the item is moved above every open item),
 * drop (`{state: "cancelled"}`) or retry (empty body). The queue refetches afterwards; SSE events
 * keep it live in between.
 */
export function usePatchQueueItem() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ itemId, patch }: PatchQueueItemArgs) => {
      const { data, error } = await api.PATCH("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: itemId } },
        body: patch,
      });
      if (error !== undefined || data === undefined) {
        throw new Error(errorMessage(error, "Could not update the queue item."));
      }
      return data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.queue() });
    },
  });
}

/**
 * Priority for "run next" (the bump): strictly above every visible item's priority and above the
 * 100 user-added priority (design §6.7), so the item is claimed next. Accepts a missing
 * overview (e.g. the paper page while `GET /queue` is still loading): the server recomputes the
 * priority over all open items anyway, so the fallback just has to clear the 100 priority.
 */
export function bumpPriority(overview: QueueOverview | null | undefined): number {
  const priorities = [
    overview?.running?.priority ?? 0,
    ...(overview?.next_items ?? []).map((item) => item.priority),
  ];
  return Math.max(100, ...priorities) + 1;
}
