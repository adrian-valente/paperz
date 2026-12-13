/**
 * The processing queue (Activity). Idle by default (no live ring, nothing
 * running); prepend `busyQueue` for Activity screenshots with a running item, a waiting list, a
 * failed item and a paused source (slide 10), or `pausedQueue` for the paused state. Only
 * library papers are ever queued.
 *
 * Activity's Usage view: `GET /usage/sources` over 30 illustrative days per external
 * source (Semantic Scholar busy and throttled, Crossref with a bad afternoon, Unpaywall's breaker
 * open), honouring `from` / `to`; override `emptySourceUsage`. The LLM side is `admin.ts`'s usage.
 */

import type { components } from "../../../src/api/schema.d.ts";
import { daysAgo, get, NOW, patch, post, reply, uuid, type FixtureRoute } from "../lib/fixture.ts";
import { ADMIN } from "./auth.ts";

type QueueOverview = components["schemas"]["QueueOverview"];
type QueueItemView = components["schemas"]["QueueItemView"];
type PaperListItem = components["schemas"]["PaperListItem"];
type SourceUsageBucket = components["schemas"]["SourceUsageBucket"];
type SourceUsageResponse = components["schemas"]["SourceUsageResponse"];
type SourceOutcomeCounts = components["schemas"]["SourceOutcomeCounts"];

// --- the queue --------------------------------------------------------------------------------

const IDLE_QUEUE: QueueOverview = {
  concurrency: 2,
  paused: false,
  paused_reason: null,
  paused_sources: [],
  running: null,
  next_items: [],
  counts: { by_state: { done: 452 } },
  eta_seconds: null,
  estimated_cost_usd: null,
};

/** A library paper being processed (real titles from the sample; ids are stable). */
function queuedPaper(index: number, title: string, year = 2026, status: PaperListItem["status"] = "queued"): PaperListItem {
  return {
    id: uuid(0x93, index + 1),
    title,
    year,
    venue: "arXiv.org",
    authors: [{ id: uuid(0x94, index + 1), name: "Author" }],
    citation_key: null,
    created_at: daysAgo(0.03),
    in_library: true,
    status,
    pdf_status: "found",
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

/** Enqueued at 09:41 by a user (`NOW` is 10:30 UTC). */
const ENQUEUED_AT = new Date(Date.parse(NOW) - 49 * 60_000).toISOString();

function queued(index: number): QueueItemView {
  const failed = index === UP_NEXT_TITLES.length - 1;
  return {
    id: uuid(0x90, index + 2),
    kind: "process",
    state: failed ? "failed" : "queued",
    current_step: null,
    priority: 10,
    position: failed ? null : index + 1,
    attempts: failed ? 3 : 0,
    enqueued_at: ENQUEUED_AT,
    started_at: null,
    // Only papers the user added are queued: the items were enqueued by the signed-in admin.
    enqueued_by: ADMIN.id,
    last_error: failed ? "Resolve failed: not found in Semantic Scholar or Crossref" : null,
    paper: queuedPaper(index + 1, UP_NEXT_TITLES[index]!),
  };
}

const BUSY_QUEUE: QueueOverview = {
  ...IDLE_QUEUE,
  running: {
    id: uuid(0x90, 1),
    kind: "process",
    state: "running",
    current_step: "analyze",
    priority: 10,
    position: null,
    attempts: 1,
    enqueued_at: ENQUEUED_AT,
    // 1:42 before the frozen clock.
    started_at: new Date(Date.parse(NOW) - 102_000).toISOString(),
    enqueued_by: ADMIN.id,
    last_error: null,
    paper: queuedPaper(0, RUNNING_TITLE, 2024, "analyzing"),
  },
  next_items: UP_NEXT_TITLES.map((_, index) => queued(index)),
  paused_sources: [{ source: "unpaywall", until: new Date(Date.parse(NOW) + 4 * 60_000).toISOString() }],
  counts: {
    by_state: { running: 2, queued: 11, failed: 1, done: 443, cancelled: 3 },
  },
  eta_seconds: 1080,
  estimated_cost_usd: 1.9,
};

const PAUSED_QUEUE: QueueOverview = {
  ...BUSY_QUEUE,
  running: null,
  paused: true,
  paused_reason: "waiting out a source rate limit",
  counts: { by_state: { queued: 11, failed: 1, done: 445, cancelled: 3 } },
};

// --- external API usage (`GET /usage/sources`) ---------------------------------------------------

interface UsageDay {
  day: string;
  ok: number;
  not_found: number;
  cache_hit: number;
  rate_limited: number;
  client_error: number;
  server_error: number;
  network_error: number;
  breaker_open: number;
}

interface SourceProfile {
  key: string;
  latencyMs: number;
  /** The day `index` days before today (0 = today), or null when the source was not called. */
  day: (index: number) => Omit<UsageDay, "day"> | null;
}

const quiet = { not_found: 0, rate_limited: 0, client_error: 0, server_error: 0, network_error: 0, breaker_open: 0 };
const wave = (index: number, period: number) => 1 + Math.sin(index / period) * 0.45;

const SOURCE_PROFILES: SourceProfile[] = [
  {
    key: "s2",
    latencyMs: 412,
    day: (index) => {
      const ok = Math.round(210 * wave(index, 2.4));
      return { ...quiet, ok, not_found: Math.round(ok * 0.06), cache_hit: Math.round(ok * 0.9), rate_limited: Math.round(ok * 0.18) };
    },
  },
  {
    key: "crossref",
    latencyMs: 655,
    day: (index) => {
      const ok = Math.round(64 * wave(index + 3, 3));
      return { ...quiet, ok, not_found: Math.round(ok * 0.1), cache_hit: Math.round(ok * 0.35), server_error: index === 3 ? 6 : 0 };
    },
  },
  {
    key: "arxiv",
    latencyMs: 930,
    day: (index) => (index % 4 === 1 ? null : { ...quiet, ok: Math.round(9 * wave(index, 1.7)), cache_hit: 4 }),
  },
  {
    key: "biorxiv",
    latencyMs: 310,
    day: (index) => (index % 9 === 2 ? { ...quiet, ok: 2, not_found: 1, cache_hit: 0 } : null),
  },
  {
    key: "pubmed",
    latencyMs: 268,
    day: (index) => (index % 3 === 0 ? { ...quiet, ok: 5, cache_hit: 2 } : null),
  },
  {
    key: "unpaywall",
    latencyMs: 540,
    day: (index) => {
      const ok = Math.round(38 * wave(index + 1, 2));
      return index === 0
        ? { ...quiet, ok: 12, cache_hit: 9, rate_limited: 14, network_error: 3, breaker_open: 12 }
        : { ...quiet, ok, not_found: Math.round(ok * 0.2), cache_hit: Math.round(ok * 0.5) };
    },
  },
];

const OUTCOME_KEYS = [
  "ok",
  "not_found",
  "cache_hit",
  "rate_limited",
  "client_error",
  "server_error",
  "network_error",
  "breaker_open",
] as const satisfies readonly (keyof SourceOutcomeCounts)[];

function stats(days: readonly UsageDay[], latencyMs: number): Omit<SourceUsageBucket, "key" | "days" | "breaker_open_until"> {
  const outcomes = Object.fromEntries(
    OUTCOME_KEYS.map((key) => [key, days.reduce((total, day) => total + day[key], 0)]),
  ) as Required<SourceOutcomeCounts>;
  const requests =
    outcomes.ok + outcomes.not_found + outcomes.rate_limited + outcomes.client_error + outcomes.server_error + outcomes.network_error;
  const looked = requests + outcomes.cache_hit;
  return {
    requests,
    cache_hits: outcomes.cache_hit,
    errors: outcomes.client_error + outcomes.server_error + outcomes.network_error,
    rate_limited: outcomes.rate_limited,
    cache_hit_rate: looked > 0 ? outcomes.cache_hit / looked : null,
    mean_latency_ms: requests > 0 ? latencyMs : null,
    outcomes,
  };
}

function sourceUsage(from: string | null, to: string | null, empty = false): SourceUsageResponse {
  const inRange = (day: string) => (from === null || day >= from) && (to === null || day < to);
  const all: UsageDay[] = [];
  const buckets = SOURCE_PROFILES.map((profile): SourceUsageBucket => {
    const days: UsageDay[] = [];
    if (!empty) {
      for (let index = 29; index >= 0; index -= 1) {
        const day = daysAgo(index).slice(0, 10);
        const row = profile.day(index);
        if (row !== null && inRange(day)) days.push({ day, ...row });
      }
    }
    all.push(...days);
    const bucketStats = stats(days, profile.latencyMs);
    return {
      key: profile.key,
      ...bucketStats,
      days: days.map((day) => ({
        day: day.day,
        requests: day.ok + day.not_found + day.rate_limited + day.client_error + day.server_error + day.network_error,
        cache_hits: day.cache_hit,
        errors: day.client_error + day.server_error + day.network_error,
        rate_limited: day.rate_limited,
      })),
      breaker_open_until: profile.key === "unpaywall" && !empty ? new Date(Date.parse(NOW) + 4 * 60_000).toISOString() : null,
    };
  });
  const totals = stats(all, 0);
  const latencyTotal = buckets.reduce((sum, bucket) => sum + (bucket.mean_latency_ms ?? 0) * bucket.requests, 0);
  return {
    group: "source",
    from,
    to,
    buckets,
    totals: { ...totals, mean_latency_ms: totals.requests > 0 ? latencyTotal / totals.requests : null },
  };
}

export const routes: FixtureRoute[] = [
  get("/api/v1/usage/sources", ({ query }) => sourceUsage(query.get("from"), query.get("to"))),
  get("/api/v1/queue", () => IDLE_QUEUE),
  post("/api/v1/queue/pause", () => reply.noContent()),
  post("/api/v1/queue/resume", () => reply.noContent()),
];

/** The queue at work (Activity, the sidebar's live ring). */
export const busyQueue: FixtureRoute[] = [
  get("/api/v1/queue", () => BUSY_QUEUE),
  patch("/api/v1/queue/items/{item_id}", ({ params }) => {
    const item = BUSY_QUEUE.next_items?.find((candidate) => candidate.id === params.item_id);
    return item ?? reply.status(404);
  }),
];

/** No request to an external API recorded in the range (a fresh install). */
export const emptySourceUsage: FixtureRoute[] = [
  get("/api/v1/usage/sources", ({ query }) => sourceUsage(query.get("from"), query.get("to"), true)),
];

/** The queue paused by hand (Activity's paused notice and Resume). */
export const pausedQueue: FixtureRoute[] = [
  get("/api/v1/queue", () => PAUSED_QUEUE),
];
