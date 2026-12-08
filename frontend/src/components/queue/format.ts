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

/** A ticking clock for the running item (A10, slide 10): `0:21`, `1:42`, `1:02:03`. */
export function formatClock(totalSeconds: number): string {
  const seconds = Number.isFinite(totalSeconds) ? Math.max(0, Math.floor(totalSeconds)) : 0;
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = String(seconds % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${String(minutes).padStart(2, "0")}:${rest}` : `${minutes}:${rest}`;
}

/** A calm estimate for the Activity numbers: `< 1 min`, `≈ 18 min`, `≈ 2 h 05 min`; null when
 * the server has no estimate. */
export function formatApproxDuration(totalSeconds: number | null | undefined): string | null {
  if (totalSeconds === null || totalSeconds === undefined || !Number.isFinite(totalSeconds)) return null;
  const minutes = Math.round(Math.max(0, totalSeconds) / 60);
  if (minutes < 1) return "< 1 min";
  if (minutes < 60) return `≈ ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest === 0 ? `≈ ${hours} h` : `≈ ${hours} h ${String(rest).padStart(2, "0")} min`;
}

/** "in 4 min", "in 1 h 05 min", "any moment now" until an ISO time. */
export function formatUntil(iso: string, now: number): string {
  const seconds = (Date.parse(iso) - now) / 1000;
  if (!Number.isFinite(seconds) || seconds < 60) return "any moment now";
  const approx = formatApproxDuration(seconds);
  return approx === null ? "soon" : `in ${approx.replace("≈ ", "")}`;
}
