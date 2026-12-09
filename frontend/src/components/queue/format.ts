/** Duration, cost and countdown formatting for the queue view. */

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

/** A ticking clock for the running item: `0:21`, `1:42`, `1:02:03`. */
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
