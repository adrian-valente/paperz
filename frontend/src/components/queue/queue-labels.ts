/** Display words for the Activity page (A10): item kinds, sources, the enqueued-by audit trail. */

import type { ExplorationRunView, QueueItemView } from "@/components/queue/api";

export function kindLabel(kind: QueueItemView["kind"]): string {
  switch (kind) {
    case "process":
      return "Process";
    case "reprocess":
      return "Reprocess";
    case "resume_after_pdf":
      return "Resume after PDF";
  }
}

const SOURCE_NAMES: Record<string, string> = {
  s2: "Semantic Scholar",
  crossref: "Crossref",
  arxiv: "arXiv",
  biorxiv: "bioRxiv",
  pubmed: "PubMed",
  unpaywall: "Unpaywall",
};

/** "Semantic Scholar" for `s2`; an unknown source keeps its key. */
export function sourceName(source: string): string {
  return SOURCE_NAMES[source] ?? source;
}

/** "Freehand: The Bitter Lesson…" → "Freehand"; a title without a colon stays whole. */
export function shortTitle(title: string | null | undefined): string {
  const text = (title ?? "").trim();
  if (text === "") return "Untitled paper";
  const head = text.split(":")[0]!.trim();
  return head.length >= 3 && head.length < text.length ? head : text;
}

/**
 * Who put the item in the queue (design §6.7 audit trail): the exploration run's seed (by its
 * short title), you, another user, or the system.
 */
export function enqueuedByLabel(
  item: Pick<QueueItemView, "exploration_run_id" | "enqueued_by">,
  runs: readonly ExplorationRunView[] | undefined,
  currentUserId: string | null | undefined,
): string {
  if (item.exploration_run_id != null) {
    const run = runs?.find((candidate) => candidate.id === item.exploration_run_id);
    return run !== undefined ? shortTitle(run.seed_paper.title) : "exploration";
  }
  if (item.enqueued_by != null) {
    return item.enqueued_by === currentUserId ? "you" : `user ${item.enqueued_by.slice(0, 8)}`;
  }
  return "system";
}

/** The origin of the running item, as a phrase: "Explored from Freehand", "Added by you". */
export function originPhrase(
  item: Pick<QueueItemView, "exploration_run_id" | "enqueued_by">,
  runs: readonly ExplorationRunView[] | undefined,
  currentUserId: string | null | undefined,
): string {
  const by = enqueuedByLabel(item, runs, currentUserId);
  if (item.exploration_run_id != null) return by === "exploration" ? "From an exploration" : `Explored from ${by}`;
  if (by === "system") return "Queued by the system";
  return `Added by ${by}`;
}

const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const DAY_TIME = new Intl.DateTimeFormat(undefined, {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});
const FULL = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

/** "09:41" today, "5 Dec, 09:41" on another day. */
export function formatQueueTime(iso: string | null | undefined, now: number = Date.now()): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toDateString() === new Date(now).toDateString() ? TIME.format(date) : DAY_TIME.format(date);
}

export function formatFullTime(iso: string | null | undefined): string {
  if (iso == null) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : FULL.format(date);
}
