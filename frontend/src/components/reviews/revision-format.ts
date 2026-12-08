/** How a review revision reads: its trigger's word and the one-line preview of the history row. */

import { formatWhen } from "@/components/reviews/review-time";
import type { ReviewRevisionSummary } from "@/components/reviews/use-reviews";

export const TRIGGER_LABELS: Record<ReviewRevisionSummary["trigger"], string> = {
  nightly: "Nightly",
  manual: "Manual",
  auto_full: "Auto full",
  merge: "Merge",
  edit: "Edit",
  restore: "Restore",
};

/** "Manual · LLM · 5 Dec, 14:20": one revision on one line (the history row's preview). */
export function revisionPreview(revision: ReviewRevisionSummary): string {
  const author = revision.author === "llm" ? "LLM" : "User";
  return `${TRIGGER_LABELS[revision.trigger] ?? revision.trigger} · ${author} · ${formatWhen(revision.created_at)}`;
}

