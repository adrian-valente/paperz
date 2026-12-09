/** Display words and numbers of the Usage view's external API rows (sprint 5 S2). */

import type { SourceOutcomeCounts } from "@/components/queue/usage-api";

const GROUPED = new Intl.NumberFormat("en-US");

/** `1,204`; `—` for a missing value. */
export function formatCount(value: number | null | undefined): string {
  return value == null ? "—" : GROUPED.format(value);
}

/** A share as a whole percentage: `38%`, `< 1%` for a small non-zero share; `—` when there is
 * nothing to divide (no request and no cache hit). */
export function formatShare(rate: number | null | undefined): string {
  if (rate == null || !Number.isFinite(rate)) return "—";
  if (rate > 0 && rate < 0.005) return "< 1%";
  return `${Math.round(rate * 100)}%`;
}

/** A mean latency: `85 ms`, `1.4 s`, `12 s`; `—` when no request left. */
export function formatLatency(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = ms / 1000;
  return seconds < 10 ? `${seconds.toFixed(1)} s` : `${Math.round(seconds)} s`;
}

/** Every outcome, in the order the breakdown lists them, with its words. `problem`: shown in
 * amber when non-zero. */
export const OUTCOME_ROWS: ReadonlyArray<{ key: keyof SourceOutcomeCounts; label: string; problem: boolean }> = [
  { key: "ok", label: "Answered", problem: false },
  { key: "not_found", label: "Not found (404)", problem: false },
  { key: "cache_hit", label: "From the cache", problem: false },
  { key: "rate_limited", label: "Rate-limited (429)", problem: true },
  { key: "client_error", label: "Client errors (4xx)", problem: true },
  { key: "server_error", label: "Server errors (5xx)", problem: true },
  { key: "network_error", label: "Network errors", problem: true },
  { key: "breaker_open", label: "Refused, breaker open", problem: true },
];
