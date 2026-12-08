/**
 * The review builds in flight (`review-build-store.ts`): the three steps from the stream's
 * `review.build` events (run-level and label-level), failure and skip, the end when the page
 * shows the LLM revision the build wrote, the expiry and the `sessionStorage` mirror.
 */
import { act, renderHook } from "@testing-library/react";

import {
  applyReviewBuildEvent,
  BUILD_TTL_MS,
  clearReviewBuild,
  landedOn,
  reduceReviewBuild,
  REVIEW_BUILDS_STORAGE_KEY,
  resetReviewBuilds,
  startReviewBuild,
  useReviewBuild,
  type ReviewBuild,
} from "@/components/reviews/review-build-store";

const BUILD: ReviewBuild = {
  labelId: "label-1",
  runId: "run-1",
  kind: "update",
  phase: "queued",
  startedAt: 1_000,
  baseUpdatedAt: "2026-12-01T10:00:00Z",
};

beforeEach(() => {
  window.sessionStorage.clear();
  resetReviewBuilds();
});

describe("reduceReviewBuild", () => {
  it("goes queued → running (the run starts) → saving (the label is built)", () => {
    const running = reduceReviewBuild(BUILD, { type: "review.build", run_id: "run-1", label_id: null, state: "running" });
    expect(running.phase).toBe("running");
    const saving = reduceReviewBuild(running, { type: "review.build", run_id: "run-1", label_id: "label-1", state: "done" });
    expect(saving.phase).toBe("saving");
  });

  it("ignores other runs and other labels", () => {
    expect(reduceReviewBuild(BUILD, { type: "review.build", run_id: "run-2", label_id: null, state: "running" })).toBe(BUILD);
    expect(reduceReviewBuild(BUILD, { type: "review.build", run_id: "run-1", label_id: "label-2", state: "done" })).toBe(BUILD);
    expect(reduceReviewBuild(BUILD, { type: "review.updated", label_id: "label-2", revision_id: "r", author: "llm" })).toBe(BUILD);
  });

  it("ends in failed or skipped, and stays there", () => {
    const failed = reduceReviewBuild(BUILD, { type: "review.build", run_id: "run-1", label_id: null, state: "failed" });
    expect(failed.phase).toBe("failed");
    expect(reduceReviewBuild(failed, { type: "review.build", run_id: "run-1", label_id: "label-1", state: "done" })).toBe(failed);
    const skipped = reduceReviewBuild(BUILD, { type: "review.build", run_id: "run-1", label_id: "label-1", state: "skipped" });
    expect(skipped.phase).toBe("skipped");
  });

  it("a new LLM revision of the label means it is saving", () => {
    expect(reduceReviewBuild(BUILD, { type: "review.updated", label_id: "label-1", revision_id: "r", author: "llm" }).phase).toBe("saving");
  });
});

describe("landedOn", () => {
  const page = { has_page: true, updated_at: "2026-12-01T10:00:00Z", updated_by: "llm" };
  it("is true once the page shows another LLM revision than the one the build started from", () => {
    expect(landedOn(BUILD, page)).toBe(false);
    expect(landedOn(BUILD, { ...page, updated_at: "2026-12-02T10:00:00Z" })).toBe(true);
    expect(landedOn(BUILD, { ...page, updated_at: "2026-12-02T10:00:00Z", updated_by: "user" })).toBe(false);
    expect(landedOn({ ...BUILD, baseUpdatedAt: null }, { ...page, updated_at: "2026-12-02T10:00:00Z" })).toBe(false);
  });
});

describe("the store", () => {
  it("records a build, follows the stream, mirrors sessionStorage and forgets on clear", () => {
    const { result } = renderHook(() => useReviewBuild("label-1", () => 2_000));
    expect(result.current).toBeNull();
    act(() => startReviewBuild(BUILD));
    expect(result.current?.phase).toBe("queued");
    act(() => applyReviewBuildEvent({ type: "review.build", run_id: "run-1", label_id: null, state: "running" }));
    expect(result.current?.phase).toBe("running");
    expect(JSON.parse(window.sessionStorage.getItem(REVIEW_BUILDS_STORAGE_KEY) ?? "{}")["label-1"].phase).toBe("running");
    // A reload reads it back.
    act(() => resetReviewBuilds());
    expect(result.current?.phase).toBe("running");
    act(() => clearReviewBuild("label-1"));
    expect(result.current).toBeNull();
  });

  it("forgets a build the stream never finished after the expiry", () => {
    startReviewBuild(BUILD);
    const { result } = renderHook(() => useReviewBuild("label-1", () => BUILD.startedAt + BUILD_TTL_MS + 1));
    expect(result.current).toBeNull();
  });
});
