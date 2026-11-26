/**
 * Paused sources (open circuit breakers, design §6.2). The list lives in the queue overview
 * but is cached under the `sources` query key so `source.paused` SSE events refresh it.
 */

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Skeleton } from "@/components/ui/skeleton";
import { usePausedSources } from "@/components/queue/api";
import { formatDateTime } from "@/lib/format";

export function PausedSourcesAlert() {
  const sources = usePausedSources();
  if (sources.isPending) return <Skeleton className="h-10 w-full" />;
  // A failing overview is surfaced by the page-level queue error; don't repeat it here.
  if (sources.isError) return null;
  if (sources.data.length === 0) return null;
  return (
    <Alert>
      <AlertTitle>Paused sources</AlertTitle>
      <AlertDescription>
        <ul className="flex flex-col gap-1">
          {sources.data.map((paused) => (
            <li key={paused.source}>
              <span className="font-medium">{paused.source}</span> is paused
              {paused.until != null ? ` until ${formatDateTime(paused.until)}` : ""} — its circuit
              breaker is open; queued papers wait instead of failing.
            </li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
