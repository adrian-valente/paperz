/**
 * The processing queue and exploration runs (Activity), and the shell's sidebar counts. Idle by
 * default (no live ring, nothing running); prepend `busyQueue` for Activity screenshots with a
 * running item, a waiting list, a failed item, exploration runs and a paused source (slide 10),
 * or `pausedQueue` for the paused state.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, NOW, patch, post, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { LABELS } from "./labels.ts";
import { LIBRARY_ITEMS } from "./library.ts";
import { FREEHAND_ID } from "./papers.ts";
import { COUNTS, LIBRARY_ROWS } from "./sample-data.ts";

type QueueOverview = components["schemas"]["QueueOverview"];
type QueueItemView = components["schemas"]["QueueItemView"];
type PaperListItem = components["schemas"]["PaperListItem"];
type ExplorationRunView = components["schemas"]["ExplorationRunView"];
type LibraryCounts = components["schemas"]["LibraryCounts"];

// --- the sidebar's library counts (`GET /papers/counts`) -------------------------------------

/** The live library's presets (452 resolved papers, 41 seeds, 37 without a PDF on slide 02) and
 * the sample's labels with their counts in the 30 sample rows. */
export const LIBRARY_COUNTS: LibraryCounts = {
  all: COUNTS.library_resolved,
  seeds: 41,
  explored: COUNTS.library_resolved - 41,
  needs_pdf: 37,
  labels: Object.fromEntries(
    LABELS.filter((label) => (label.paper_count ?? 0) > 0).map((label) => [label.id, label.paper_count ?? 0]),
  ),
};

// --- the queue --------------------------------------------------------------------------------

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

const FREEHAND_RUN_ID = uuid(0x92, 1);
const SEED_RUN_ID = uuid(0x92, 2);
const FREEHAND_ITEM = LIBRARY_ITEMS[LIBRARY_ROWS.findIndex((row) => row[0].startsWith("Freehand"))] ?? LIBRARY_ITEMS[1]!;

/** A reference of Freehand being explored (real titles from the sample; ids are stable). */
function reference(index: number, title: string, year = 2026): PaperListItem {
  return {
    id: uuid(0x93, index + 1),
    title,
    year,
    venue: "arXiv.org",
    authors: [{ id: uuid(0x94, index + 1), name: "Author" }],
    citation_key: null,
    created_at: daysAgo(0.03),
    is_seed: false,
    min_depth: 1,
    status: "queued",
    pdf_status: "unknown",
    primary_type: null,
    citing_count: 0,
    labels: [],
  };
}

const RUNNING_TITLE = "SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering";
const UP_NEXT_TITLES = [
  "Mid-Harness: Scaling Actions Between Model and Harness for Terminal Agents",
  "Finding the Right Fit: Model-Harness Interactions across Agent Tasks",
  "Rethinking Verification in Agent Harnesses",
  "Stop Comparing LLM Agents Without Disclosing the Harness",
  "SkillOpt: Executive Strategy for Self-Evolving Agent Skills",
  "Terminal-Bench: Benchmarking Agents on Hard, Realistic Tasks in Command Line Interfaces",
  "The Bitter Lesson of Tool Calling",
  "AutomationBench",
  "Agents' Last Exam",
  "Can Coding Agents Sustain Continual Evolution without Forgetting?",
  "OpenHands: An Open Platform for AI Software Developers as Generalist Agents",
  "Terminus 2: the Terminal-Bench reference agent",
];

/** Enqueued at 09:41 by Freehand's exploration (`NOW` is 10:30 UTC). */
const ENQUEUED_AT = new Date(Date.parse(NOW) - 49 * 60_000).toISOString();

function queued(index: number): QueueItemView {
  const failed = index === UP_NEXT_TITLES.length - 1;
  return {
    id: uuid(0x90, index + 2),
    kind: "process",
    state: failed ? "failed" : "queued",
    current_step: null,
    depth: 1,
    priority: 10,
    position: failed ? null : index + 1,
    attempts: failed ? 3 : 0,
    enqueued_at: ENQUEUED_AT,
    started_at: null,
    exploration_run_id: FREEHAND_RUN_ID,
    enqueued_by: null,
    last_error: failed ? "Resolve failed: not found in Semantic Scholar or Crossref" : null,
    paper: reference(index + 1, UP_NEXT_TITLES[index]!),
  };
}

export const BUSY_QUEUE: QueueOverview = {
  ...IDLE_QUEUE,
  running: {
    id: uuid(0x90, 1),
    kind: "process",
    state: "running",
    current_step: "analyze",
    depth: 1,
    priority: 10,
    position: null,
    attempts: 1,
    enqueued_at: ENQUEUED_AT,
    // 1:42 before the frozen clock.
    started_at: new Date(Date.parse(NOW) - 102_000).toISOString(),
    exploration_run_id: FREEHAND_RUN_ID,
    enqueued_by: null,
    last_error: null,
    paper: reference(0, RUNNING_TITLE, 2024),
  },
  next_items: UP_NEXT_TITLES.map((_, index) => queued(index)),
  paused_sources: [{ source: "unpaywall", until: new Date(Date.parse(NOW) + 4 * 60_000).toISOString() }],
  counts: {
    by_state: { running: 2, queued: 11, failed: 1, done: 443, cancelled: 3 },
    by_depth: { "0": 1, "1": 12, "2": 1 },
  },
  eta_seconds: 1080,
  estimated_cost_usd: 1.9,
};

export const PAUSED_QUEUE: QueueOverview = {
  ...BUSY_QUEUE,
  running: null,
  paused: true,
  paused_reason: "waiting out a source rate limit",
  counts: { by_state: { queued: 11, failed: 1, done: 445, cancelled: 3 }, by_depth: { "1": 12 } },
};

export const EXPLORATION_RUNS: ExplorationRunView[] = [
  {
    id: FREEHAND_RUN_ID,
    seed_paper: { ...FREEHAND_ITEM, id: FREEHAND_ID },
    max_depth: 2,
    state: "active",
    started_at: ENQUEUED_AT,
    counts: { discovered: 34, queued: 9, ready: 18, needs_pdf: 2, failed: 1, unexplored: 4 },
  },
  {
    id: SEED_RUN_ID,
    seed_paper: LIBRARY_ITEMS[0]!,
    max_depth: 1,
    state: "paused",
    started_at: daysAgo(2),
    counts: { discovered: 40, queued: 28, ready: 10, needs_pdf: 2, failed: 0, unexplored: 0 },
  },
];

export const routes: FixtureRoute[] = [
  get("/api/v1/papers/counts", () => LIBRARY_COUNTS),
  get("/api/v1/queue", () => IDLE_QUEUE),
  get("/api/v1/exploration-runs", () => ({ items: [], next_cursor: null })),
  post("/api/v1/queue/pause", () => reply.noContent()),
  post("/api/v1/queue/resume", () => reply.noContent()),
];

/** The queue at work (Activity, the sidebar's live ring). */
export const busyQueue: FixtureRoute[] = [
  get("/api/v1/queue", () => BUSY_QUEUE),
  get("/api/v1/exploration-runs", () => ({ items: EXPLORATION_RUNS, next_cursor: null })),
  patch("/api/v1/queue/items/{item_id}", ({ params }) => {
    const item = BUSY_QUEUE.next_items?.find((candidate) => candidate.id === params.item_id);
    return item ?? reply.status(404);
  }),
];

/** The queue paused by hand (Activity's paused notice and Resume). */
export const pausedQueue: FixtureRoute[] = [
  get("/api/v1/queue", () => PAUSED_QUEUE),
  get("/api/v1/exploration-runs", () => ({ items: EXPLORATION_RUNS, next_cursor: null })),
];
