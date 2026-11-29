/**
 * Duration/ETA formatting for the queue view. Local to T11 because `@/lib/format.ts` is owned
 * by T9 and must not be edited from this lane (see HANDOFF requests).
 */

/**
 * Human-readable duration: `45s`, `3m 08s`, `1h 05m`. Negative or NaN input clamps to `0s`.
 */
export function formatDuration(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds)) return "0s";
  const seconds = Math.max(0, Math.round(totalSeconds));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const restSeconds = seconds % 60;
  if (minutes < 60) {
    return restSeconds === 0 ? `${minutes}m` : `${minutes}m ${String(restSeconds).padStart(2, "0")}s`;
  }
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  return restMinutes === 0 ? `${hours}h` : `${hours}h ${String(restMinutes).padStart(2, "0")}m`;
}

/** ETA text from `QueueOverview.eta_seconds`; `"unknown"` when the server has no estimate. */
export function formatEta(etaSeconds: number | null | undefined): string {
  if (etaSeconds === null || etaSeconds === undefined || !Number.isFinite(etaSeconds)) {
    return "unknown";
  }
  return formatDuration(etaSeconds);
}

/** Estimated remaining LLM cost from `QueueOverview.estimated_cost_usd` (design §6.7); `"—"`
 * when the server has no estimate yet (no analyzed paper to base it on). */
export function formatCost(costUsd: number | null | undefined): string {
  if (costUsd === null || costUsd === undefined || !Number.isFinite(costUsd)) {
    return "—";
  }
  if (costUsd > 0 && costUsd < 0.01) {
    return "< $0.01";
  }
  return `$${costUsd.toFixed(2)}`;
}
