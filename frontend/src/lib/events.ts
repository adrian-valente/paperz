/**
 * Live-event types. These mirror `backend/paperz/contracts/events.py` field-for-field
 * (snake_case names, string UUIDs, ISO-8601 datetimes as strings) until the generated client
 * from T8a's `schemas/events.py` replaces them — same shape, so `useEvents` and its consumers
 * keep working.
 *
 * Wire format assumption for `GET /api/v1/events` (SSE, T8b bridges Postgres NOTIFY
 * `paperz_events`): each event is sent as a named SSE event whose `event:` field is the event
 * `type` (e.g. `queue.item`) and whose `data:` is the JSON payload of the full event object
 * (including its `type`). Plain unnamed `message` events whose data carries a `type` field are
 * accepted too.
 */

import { queryKeys } from "@/lib/query-keys";

// --- enums (contracts/domain.py) -------------------------------------------------

export type PaperStatus =
  | "queued"
  | "resolving"
  | "pdf_search"
  | "needs_pdf"
  | "parsing"
  | "analyzing"
  | "exploring"
  | "ready"
  | "failed";

export type QueueItemState = "queued" | "running" | "done" | "failed" | "cancelled" | "parked";

export type ExplorationRunState = "active" | "paused" | "cancelled" | "done";

export type SourceName =
  | "s2"
  | "crossref"
  | "arxiv"
  | "biorxiv"
  | "pubmed"
  | "unpaywall"
  | "upload"
  | "extension"
  | "regex_extracted"
  | "llm_extracted"
  | "human";

// --- event payloads (contracts/events.py) ----------------------------------------

export interface QueueItemChangedEvent {
  type: "queue.item";
  item_id: string;
  paper_id: string;
  state: QueueItemState;
  priority: number;
  error: string | null;
}

export interface QueueStepChangedEvent {
  type: "queue.step";
  item_id: string;
  paper_id: string;
  /** A `StepName` value. */
  step: string;
  started_at: string;
}

export interface AnalysisProgressEvent {
  type: "analysis.substep";
  item_id: string;
  paper_id: string;
  /** An `AnalysisSubstepName` value (classify_type, summarize, classify_citations, ...). */
  substep: string;
}

export interface QueueStateChangedEvent {
  type: "queue.state";
  paused: boolean;
  concurrency: number;
  reason: string | null;
}

export interface PaperStatusChangedEvent {
  type: "paper.status";
  paper_id: string;
  status: PaperStatus;
}

export interface ExplorationRunChangedEvent {
  type: "exploration_run";
  run_id: string;
  seed_paper_id: string;
  state: ExplorationRunState;
  counts: Record<string, number>;
}

export interface SourcePausedEvent {
  type: "source.paused";
  source: SourceName;
  /** Circuit breaker opens until this time, or closes when null. */
  until: string | null;
}

/** Sprint 3: a label was created (by the LLM while labelling, or by a user). */
export interface LabelCreatedEvent {
  type: "label.created";
  label_id: string;
  pool_id: string;
  name: string;
  created_by: "llm" | "user";
}

/** Sprint 3: a label's review page got a new revision. */
export interface ReviewPageUpdatedEvent {
  type: "review.updated";
  label_id: string;
  revision_id: string;
  author: "llm" | "user";
}

/** Sprint 3: progress of a review build (`label_id` null for the run as a whole). */
export interface ReviewBuildChangedEvent {
  type: "review.build";
  run_id: string;
  label_id: string | null;
  state: "queued" | "running" | "done" | "skipped" | "failed";
}

/** Sprint 4: an annotation on a paper's PDF was created, edited or deleted. */
export interface AnnotationChangedEvent {
  type: "annotation.changed";
  paper_id: string;
  annotation_id: string;
  action: "created" | "updated" | "deleted";
}

/** Discriminated union, `type` is the discriminator — same as `contracts.events.Event`. */
export type PaperzEvent =
  | QueueItemChangedEvent
  | QueueStepChangedEvent
  | AnalysisProgressEvent
  | QueueStateChangedEvent
  | PaperStatusChangedEvent
  | ExplorationRunChangedEvent
  | SourcePausedEvent
  | LabelCreatedEvent
  | ReviewPageUpdatedEvent
  | ReviewBuildChangedEvent
  | AnnotationChangedEvent;

export const EVENT_TYPES = [
  "queue.item",
  "queue.step",
  "analysis.substep",
  "queue.state",
  "paper.status",
  "exploration_run",
  "source.paused",
  "label.created",
  "review.updated",
  "review.build",
  "annotation.changed",
] as const;

export type EventType = (typeof EVENT_TYPES)[number];

const EVENT_TYPE_SET: ReadonlySet<string> = new Set<string>(EVENT_TYPES);

/**
 * Parse an SSE `data:` payload into a typed event. Returns `null` for malformed or unknown
 * payloads (they are ignored, never thrown).
 */
export function parseEvent(data: string): PaperzEvent | null {
  let raw: unknown;
  try {
    raw = JSON.parse(data);
  } catch {
    return null;
  }
  if (typeof raw !== "object" || raw === null) return null;
  const type = (raw as { type?: unknown }).type;
  if (typeof type !== "string" || !EVENT_TYPE_SET.has(type)) return null;
  return raw as PaperzEvent;
}

/**
 * TanStack Query keys to invalidate for an event, by event type. Queue events refresh the
 * queue view; paper status changes refresh every papers query (lists and details);
 * `analysis.substep` refreshes the affected paper's detail (the paper page shows live
 * progress and the refreshed classification/summary/artifacts when the sub-step lands);
 * exploration-run events refresh the runs and the queue; source events refresh source state.
 * Sprint 3: a new label refreshes every labels query (pools, lists, the recent feed); a new
 * review revision refreshes that label's page, revisions and detail; a build event refreshes the
 * review status (and the label's page when the event is about one label).
 * Sprint 4: an annotation change refreshes that paper's annotations and its detail (the
 * annotation count); search results are left alone (re-running a search costs an embedding call).
 */
export function queryKeysForEvent(event: PaperzEvent): readonly (readonly unknown[])[] {
  switch (event.type) {
    case "queue.item":
    case "queue.step":
    case "queue.state":
      return [queryKeys.queue()];
    case "analysis.substep":
      return [queryKeys.papers.detail(event.paper_id)];
    case "paper.status":
      return [queryKeys.papers.all];
    case "exploration_run":
      return [queryKeys.explorationRuns(), queryKeys.queue()];
    case "source.paused":
      return [queryKeys.sources()];
    case "label.created":
      return [queryKeys.labels.all];
    case "review.updated":
      return [
        queryKeys.reviews.page(event.label_id),
        queryKeys.reviews.revisions(event.label_id),
        queryKeys.labels.detail(event.label_id),
      ];
    case "review.build":
      return event.label_id === null
        ? [queryKeys.reviews.status()]
        : [queryKeys.reviews.status(), queryKeys.reviews.page(event.label_id)];
    case "annotation.changed":
      return [queryKeys.annotations.paper(event.paper_id), queryKeys.papers.detail(event.paper_id)];
  }
}
