/**
 * Review builds in flight, as this browser knows them (A7 live status, sprint 5).
 *
 * A build starts when the user confirms a rebuild dialog (`POST …/review/rebuild` answers with
 * the run id) and then moves through three steps the stream reports (`review.build` events, see
 * `reviews/engine.py`):
 *
 *   1. queued   — the job waits on the maintenance queue (the POST answered);
 *   2. running  — the run started (`review.build {run_id, label_id: null, state: running}`): the
 *                 LLM is writing;
 *   3. saving   — the label is built (`{label_id, state: done}`); the new revision follows at once
 *                 (`review.updated`), the page refetches and the build is over.
 *
 * `failed` and `skipped` end a build without a new revision and stay until dismissed (or
 * retried). A build is also over when the page shows a revision written by the LLM after the
 * build was requested (`landedOn`), so a missed event never leaves a stale status. The store is a
 * module singleton mirrored in `sessionStorage` (a reload keeps it; other tabs keep their own),
 * and entries expire after `BUILD_TTL_MS`.
 */

import { useSyncExternalStore } from "react";

import { useLiveEvent } from "@/components/layout/live-events";
import type { PaperzEvent } from "@/lib/events";

export type ReviewBuildPhase = "queued" | "running" | "saving" | "failed" | "skipped";
export type ReviewBuildKind = "write" | "update" | "rebuild";

export interface ReviewBuild {
  labelId: string;
  /** `review_build_runs` id from the rebuild response (events are matched on it). */
  runId: string | null;
  /** Write (the label had no review), update (incremental) or rebuild (full). */
  kind: ReviewBuildKind;
  phase: ReviewBuildPhase;
  /** Client clock when the build was requested (expiry only). */
  startedAt: number;
  /** The page's `updated_at` when the build was requested: an LLM revision with another one means it landed. */
  baseUpdatedAt: string | null;
}

export const REVIEW_BUILDS_STORAGE_KEY = "paperz.review-builds.v1";
/** A build the stream never finished (closed tab, missed events) is forgotten after this long. */
export const BUILD_TTL_MS = 30 * 60_000;

/** The three steps of a build in progress, for the status line ("step 2 of 3"). */
export const BUILD_STEPS: Record<"queued" | "running" | "saving", { index: number; noun: string }> = {
  queued: { index: 1, noun: "queued" },
  running: { index: 2, noun: "writing" },
  saving: { index: 3, noun: "saving" },
};
export const BUILD_STEP_COUNT = 3;

type Builds = Readonly<Record<string, ReviewBuild>>;

const listeners = new Set<() => void>();
let builds: Builds = readStored();

function isBuild(value: unknown): value is ReviewBuild {
  if (typeof value !== "object" || value === null) return false;
  const record = value as Record<string, unknown>;
  return (
    typeof record.labelId === "string" &&
    (typeof record.runId === "string" || record.runId === null) &&
    typeof record.kind === "string" &&
    typeof record.phase === "string" &&
    typeof record.startedAt === "number"
  );
}

function readStored(): Builds {
  try {
    const raw = window.sessionStorage.getItem(REVIEW_BUILDS_STORAGE_KEY);
    const parsed: unknown = raw === null ? null : JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null) return {};
    const entries = Object.values(parsed as Record<string, unknown>).filter(isBuild);
    return Object.fromEntries(entries.map((build) => [build.labelId, build]));
  } catch {
    return {};
  }
}

function commit(next: Builds): void {
  builds = next;
  try {
    window.sessionStorage.setItem(REVIEW_BUILDS_STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Storage unavailable: the status still works for this page's lifetime.
  }
  for (const listener of [...listeners]) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function snapshot(): Builds {
  return builds;
}

/** Record a build the user just started (replaces any earlier one of the label). */
export function startReviewBuild(build: ReviewBuild): void {
  commit({ ...builds, [build.labelId]: build });
}

/** Forget a label's build (dismissed, landed or expired). */
export function clearReviewBuild(labelId: string): void {
  if (!(labelId in builds)) return;
  const next = { ...builds };
  delete next[labelId];
  commit(next);
}

/** Test hook: forget every build and re-read the storage. */
export function resetReviewBuilds(): void {
  builds = readStored();
  for (const listener of [...listeners]) listener();
}

function withPhase(build: ReviewBuild, phase: ReviewBuildPhase): ReviewBuild {
  return build.phase === phase ? build : { ...build, phase };
}

/** The next state of one build for one event (pure; unrelated events return it unchanged). */
export function reduceReviewBuild(build: ReviewBuild, event: PaperzEvent): ReviewBuild {
  if (build.phase === "failed" || build.phase === "skipped") return build;
  if (event.type === "review.updated") {
    return event.label_id === build.labelId && event.author === "llm" ? withPhase(build, "saving") : build;
  }
  if (event.type !== "review.build") return build;
  const sameRun = build.runId !== null && event.run_id === build.runId;
  if (event.label_id === build.labelId && (sameRun || build.runId === null)) {
    switch (event.state) {
      case "queued":
        return build;
      case "running":
        return withPhase(build, "running");
      case "done":
        return withPhase(build, "saving");
      case "failed":
        return withPhase(build, "failed");
      case "skipped":
        return withPhase(build, "skipped");
    }
  }
  if (event.label_id === null && sameRun) {
    switch (event.state) {
      case "running":
        return build.phase === "queued" ? withPhase(build, "running") : build;
      case "failed":
        return withPhase(build, "failed");
      default:
        return build;
    }
  }
  return build;
}

/** Apply a live event to every build in flight. */
export function applyReviewBuildEvent(event: PaperzEvent): void {
  if (event.type !== "review.build" && event.type !== "review.updated") return;
  let changed = false;
  const next: Record<string, ReviewBuild> = {};
  for (const [labelId, build] of Object.entries(builds)) {
    const updated = reduceReviewBuild(build, event);
    if (updated !== build) changed = true;
    next[labelId] = updated;
  }
  if (changed) commit(next);
}

/** The label's build in flight, or null (expired entries read as null). */
export function useReviewBuild(labelId: string, now: () => number = Date.now): ReviewBuild | null {
  const all = useSyncExternalStore(subscribe, snapshot, snapshot);
  const build = all[labelId] ?? null;
  if (build === null) return null;
  return now() - build.startedAt > BUILD_TTL_MS ? null : build;
}

/** Feed the shared live stream into the store while the component is mounted. */
export function useReviewBuildLive(): void {
  useLiveEvent(applyReviewBuildEvent);
}

/**
 * Whether the page already shows the build's result: an LLM revision saved after the build was
 * requested (another `updated_at` than the one the build started from).
 */
export function landedOn(
  build: ReviewBuild,
  page: { has_page: boolean; updated_at: string; updated_by: string } | undefined,
): boolean {
  if (page === undefined || !page.has_page || page.updated_by !== "llm") return false;
  // Without a known starting point only the stream (or the expiry) can end the build.
  return build.baseUpdatedAt !== null && page.updated_at !== build.baseUpdatedAt;
}

/** True while the build is still working (not failed, not skipped). */
export function isBuildActive(build: ReviewBuild | null): boolean {
  return build !== null && build.phase !== "failed" && build.phase !== "skipped";
}
