/**
 * Paused sources (open circuit breakers, design §6.2) as one amber line each (A10, slide 10):
 * "Paused source: Unpaywall · retries in 4 min". The list lives in the queue overview but is
 * cached under the `sources` query key so `source.paused` SSE events refresh it.
 */

import { StatusDot } from "@/components/primitives/status-dot";
import { usePausedSources } from "@/components/queue/api";
import { formatUntil } from "@/components/queue/format";
import { formatFullTime, sourceName } from "@/components/queue/queue-labels";
import { useNow } from "@/components/queue/use-now";

export function PausedSources() {
  const sources = usePausedSources();
  const now = useNow(30_000);
  // A failing overview is surfaced by the page-level queue error; don't repeat it here.
  if (sources.isPending || sources.isError || sources.data.length === 0) return null;
  return (
    <ul aria-label="Paused sources" className="flex flex-col gap-1.5">
      {sources.data.map((paused) => (
        <li
          key={paused.source}
          className="flex items-baseline gap-2 text-[0.8125rem] text-amber-ink"
          title={paused.until != null ? `Closed until ${formatFullTime(paused.until)}` : undefined}
        >
          <StatusDot tone="amber" className="relative top-[-1px] shrink-0" />
          <span>
            Paused source: <span className="font-[560]">{sourceName(paused.source)}</span>
            {" · "}
            {paused.until != null ? `retries ${formatUntil(paused.until, now)}` : "retries soon"}
            <span className="text-ink-2"> — its circuit breaker is open; queued papers wait instead of failing.</span>
          </span>
        </li>
      ))}
    </ul>
  );
}
