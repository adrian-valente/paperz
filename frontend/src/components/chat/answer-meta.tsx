/**
 * Under each answer: its status and cost (sprint 7). "$0.012" when completed; "Stopped",
 * "Cut short (budget)" or the error when not completed; while the turn runs, nothing but the
 * composer's Stop.
 */

import type { TurnStatus } from "@/lib/chat-stream";

/** `$0.012`, `$1.500`, `$0.0004`. */
export function formatChatCost(usd: number): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 3,
    maximumFractionDigits: 4,
  }).format(usd);
}

/** The status words of a not-completed turn. */
export function turnStatusLabel(status: TurnStatus): string {
  switch (status) {
    case "cancelled":
      return "Stopped";
    case "budget_exhausted":
      return "Cut short (budget)";
    case "failed":
      return "Failed";
    case "running":
      return "";
    case "completed":
      return "";
  }
}

/** What an empty answer says, from its status ("Stopped before answering"). */
export function emptyAnswerText(status: TurnStatus | null): string {
  switch (status) {
    case "cancelled":
      return "Stopped before answering";
    case "budget_exhausted":
      return "Cut short before answering";
    case "failed":
      return "Failed before answering";
    default:
      return "…";
  }
}

/**
 * The quiet line under an answer: its status (when not completed) and its cost, e.g.
 * "Stopped · $0.004", "$0.012", or the error message of a failed turn.
 */
export function AnswerMetaLine({
  status,
  costUsd,
  error,
}: {
  status: TurnStatus | null;
  costUsd: number | null;
  error: string | null;
}) {
  const parts: string[] = [];
  if (status !== null && status !== "completed" && status !== "running") {
    parts.push(error !== null && status === "failed" ? error : turnStatusLabel(status));
  }
  if (costUsd !== null && costUsd > 0) parts.push(formatChatCost(costUsd));
  if (parts.length === 0) return null;
  return (
    <p className="mt-2 text-xs text-ink-2" data-answer-meta>
      {parts.join(" · ")}
    </p>
  );
}
