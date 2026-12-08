/**
 * The processing queue and exploration runs. Idle by default (no live ring, nothing running);
 * prepend `busyQueue` for Activity screenshots with a running item and a waiting list.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, post, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { LIBRARY_ITEMS } from "./library.ts";

type QueueOverview = components["schemas"]["QueueOverview"];
type QueueItemView = components["schemas"]["QueueItemView"];

export const IDLE_QUEUE: QueueOverview = {
  concurrency: 2,
  paused: false,
  paused_reason: null,
  paused_sources: [],
  running: null,
  next_items: [],
  counts: { by_state: { done: 452 }, by_depth: {} },
  eta_seconds: null,
  estimated_cost_usd: null,
};

function queueItem(index: number, state: QueueItemView["state"], step: string | null): QueueItemView {
  const paper = LIBRARY_ITEMS[index] ?? LIBRARY_ITEMS[0]!;
  return {
    id: uuid(0x90, index + 1),
    kind: "process",
    state,
    current_step: step,
    depth: paper.min_depth,
    priority: 10 - index,
    position: state === "queued" ? index : null,
    attempts: state === "running" ? 1 : 0,
    enqueued_at: daysAgo(0.05 + index * 0.01),
    started_at: state === "running" ? daysAgo(0.002) : null,
    paper,
  };
}

export const BUSY_QUEUE: QueueOverview = {
  ...IDLE_QUEUE,
  running: queueItem(0, "running", "analyze"),
  next_items: [1, 2, 3, 4, 5, 6].map((index) => queueItem(index, "queued", null)),
  counts: { by_state: { running: 2, queued: 7, done: 443 }, by_depth: { "0": 2, "1": 7 } },
  eta_seconds: 1260,
  estimated_cost_usd: 0.42,
};

export const routes: FixtureRoute[] = [
  get("/api/v1/queue", () => IDLE_QUEUE),
  get("/api/v1/exploration-runs", () => ({ items: [], next_cursor: null })),
  post("/api/v1/queue/pause", () => reply.noContent()),
  post("/api/v1/queue/resume", () => reply.noContent()),
];

/** The queue at work (Activity, the sidebar's live ring). */
export const busyQueue: FixtureRoute[] = [get("/api/v1/queue", () => BUSY_QUEUE)];
