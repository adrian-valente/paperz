/**
 * Four numbers, not a table (A10, slide 10): items up next (with the busiest depth), the time
 * until the queue is empty (`eta_seconds`), the estimated LLM cost remaining and how many items
 * run at once. The first number opens the counts by state and by depth (design §6.7).
 */

import { ChevronDown } from "lucide-react";

import type { QueueItemState, QueueOverview } from "@/components/queue/api";
import { formatApproxDuration, formatCost } from "@/components/queue/format";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

/** Display order for the by-state counts; unknown states sort after these, alphabetically. */
const STATE_ORDER: QueueItemState[] = ["running", "queued", "parked", "failed", "done", "cancelled"];

function Stat({ value, label }: { value: string; label: string }) {
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <span className="text-lg leading-6 font-semibold text-ink tabular-nums">{value}</span>
      <span className="truncate text-xs text-ink-2">{label}</span>
    </div>
  );
}

function CountRows({ title, rows }: { title: string; rows: Array<[string, number]> }) {
  return (
    <div className="flex flex-col">
      <p className="caps pb-1">{title}</p>
      {rows.length === 0 ? (
        <p className="py-1 text-[0.8125rem] text-ink-2">—</p>
      ) : (
        <dl className="flex flex-col">
          {rows.map(([name, count]) => (
            <div key={name} className="flex h-7 items-center justify-between gap-6 text-[0.8125rem]">
              <dt className="text-ink-2">{name}</dt>
              <dd className="font-[560] text-ink tabular-nums">{count}</dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

/** What the ETA number means: nothing to wait for, a paused queue, or a running one. */
function etaLabel(overview: QueueOverview, waiting: number, eta: string | null): string {
  if (waiting === 0 && overview.running == null) return "the queue is empty";
  if (eta === null) return "time to empty unknown";
  return overview.paused ? "to empty, once resumed" : "until the queue is empty";
}

export function QueueStats({ overview }: { overview: QueueOverview }) {
  const byState = overview.counts?.by_state ?? {};
  const byDepth = overview.counts?.by_depth ?? {};

  const known = STATE_ORDER.filter((state) => byState[state] !== undefined);
  const extra = Object.keys(byState)
    .filter((state) => !known.includes(state as QueueItemState))
    .sort();
  const stateRows = [...known, ...extra].map((state): [string, number] => [
    state,
    byState[state as QueueItemState] ?? 0,
  ]);
  const depthEntries = Object.entries(byDepth)
    .map(([depth, count]): [number, number] => [Number(depth), count])
    .sort(([a], [b]) => a - b);
  const depthRows = depthEntries.map(([depth, count]): [string, number] => [`depth ${depth}`, count]);

  const waiting = (byState.queued ?? 0) + (byState.parked ?? 0);
  const busiest = depthEntries.reduce<[number, number] | null>(
    (best, entry) => (best === null || entry[1] > best[1] ? entry : best),
    null,
  );
  const eta = formatApproxDuration(overview.eta_seconds);
  const cost = formatCost(overview.estimated_cost_usd);

  return (
    <div className="grid grid-cols-2 gap-x-6 gap-y-4 px-1 sm:grid-cols-4" data-testid="queue-stats">
      <Popover>
        <PopoverTrigger
          className="-m-1.5 rounded-sm p-1.5 text-left outline-none transition-colors duration-(--duration-fast) hover:bg-ink/[0.045] focus-visible:ring-2 focus-visible:ring-ring/50 data-[state=open]:bg-ink/[0.045]"
          aria-label={`${waiting} up next: counts by state and depth`}
        >
          <span className="flex min-w-0 flex-col gap-0.5">
            <span className="text-lg leading-6 font-semibold text-ink tabular-nums">{waiting}</span>
            <span className="flex min-w-0 items-center gap-1 text-xs text-ink-2">
              <span className="truncate">
                up next
                {busiest !== null && busiest[1] > 0 ? ` · ${busiest[1]} at depth ${busiest[0]}` : ""}
              </span>
              <ChevronDown aria-hidden className="size-3 shrink-0" />
            </span>
          </span>
        </PopoverTrigger>
        <PopoverContent align="start" className="flex w-64 gap-6 rounded-lg p-4">
          <CountRows title="By state" rows={stateRows} />
          <CountRows title="By depth" rows={depthRows} />
        </PopoverContent>
      </Popover>
      <Stat value={eta ?? "—"} label={etaLabel(overview, waiting, eta)} />
      <Stat
        value={cost === "—" ? "—" : cost.startsWith("<") ? cost : `≈ ${cost}`}
        label={cost === "—" ? "LLM cost not estimated yet" : "LLM cost remaining"}
      />
      <Stat
        value={String(overview.concurrency)}
        label={overview.paused ? "at once, when resumed" : "running at once"}
      />
    </div>
  );
}
