/**
 * Live-event types. These mirror `backend/paperz/contracts/events.py` field-for-field
 * (snake_case names, string UUIDs, ISO-8601 datetimes as strings).
 *
 * Wire format of `GET /api/v1/events` (SSE bridged from the Postgres NOTIFY channel
 * `paperz_events`, see `backend/paperz/schemas/events.py`): each event is sent as a named SSE
 * event whose `event:` field is the event `type` (e.g. `queue.item`) and whose `data:` is the
 * JSON payload of the full event object (including its `type`). Plain unnamed `message` events
 * whose data carries a `type` field are accepted too.
 */

import { queryKeys } from "@/lib/query-keys";

// --- enums (contracts/domain.py) -------------------------------------------------

export type PaperStatus =
  | "unprocessed"
  | "queued"
  | "resolving"
  | "pdf_search"
  | "needs_pdf"
  | "parsing"
  | "analyzing"
  | "fetching_references"
  | "ready"
  | "failed";

export type QueueItemState = "queued" | "running" | "done" | "failed" | "cancelled" | "parked";

export type SourceName =
  | "s2"
  | "crossref"
  | "arxiv"
  | "biorxiv"
  | "pubmed"
  | "unpaywall"
  | "datacite"
  | "landing_page"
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

export interface SourcePausedEvent {
  type: "source.paused";
  source: SourceName;
  /** Circuit breaker opens until this time, or closes when null. */
  until: string | null;
}

/** A label was created (by the LLM while labelling, or by a user). */
export interface LabelCreatedEvent {
  type: "label.created";
  label_id: string;
  name: string;
  created_by: "llm" | "user";
}

/** A label's review page got a new revision. */
export interface ReviewPageUpdatedEvent {
  type: "review.updated";
  label_id: string;
  revision_id: string;
  author: "llm" | "user";
}

/** Progress of a review build (`label_id` null for the run as a whole). */
export interface ReviewBuildChangedEvent {
  type: "review.build";
  run_id: string;
  label_id: string | null;
  state: "queued" | "running" | "done" | "skipped" | "failed";
}

/** An annotation on a paper's PDF was created, edited or deleted. */
export interface AnnotationChangedEvent {
  type: "annotation.changed";
  paper_id: string;
  annotation_id: string;
  action: "created" | "updated" | "deleted";
}

/** A library paper was deleted (`DELETE /papers/{paper_id}`). */
export interface PaperDeletedEvent {
  type: "paper.deleted";
  paper_id: string;
}

/** A library paper's reference edges changed in the background `reference-search` job. */
export interface ReferencesChangedEvent {
  type: "paper.references";
  paper_id: string;
}

/** Discriminated union, `type` is the discriminator — same as `contracts.events.Event`. */
export type PaperzEvent =
  | QueueItemChangedEvent
  | QueueStepChangedEvent
  | AnalysisProgressEvent
  | QueueStateChangedEvent
  | PaperStatusChangedEvent
  | SourcePausedEvent
  | LabelCreatedEvent
  | ReviewPageUpdatedEvent
  | ReviewBuildChangedEvent
  | AnnotationChangedEvent
  | PaperDeletedEvent
  | ReferencesChangedEvent;

export const EVENT_TYPES = [
  "queue.item",
  "queue.step",
  "analysis.substep",
  "queue.state",
  "paper.status",
  "source.paused",
  "label.created",
  "review.updated",
  "review.build",
  "annotation.changed",
  "paper.deleted",
  "paper.references",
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
 * source events refresh source state.
 * A new label refreshes every labels query (the vocabulary lists and the recent feed); a new review revision
 * refreshes that label's page, revisions and detail; a build event refreshes the review status
 * (and the label's page when the event is about one label). An annotation change refreshes that
 * paper's annotations and its detail (the annotation count); search results are left alone
 * (re-running a search costs an embedding call). A `paper.references` event refreshes that
 * paper's detail (the reference counts) and its citation queries (the rows).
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
    case "paper.deleted":
      // Every papers query refreshes (the lists, the counts and the deleted paper's own detail,
      // whose refetch 404s and switches an open tab to the deleted state), plus the queue (the
      // paper's items went with it), the labels (its label counts dropped) and the graph.
      return [queryKeys.papers.all, queryKeys.queue(), queryKeys.labels.all, ["graph"]];
    case "paper.references":
      // The background reference-search job changed this paper's edges: refresh its detail (the
      // reference counts) and its citations queries (the rows, both directions).
      return [
        queryKeys.papers.detail(event.paper_id),
        queryKeys.papers.citations(event.paper_id, "out"),
        queryKeys.papers.citations(event.paper_id, "in"),
      ];
  }
}
