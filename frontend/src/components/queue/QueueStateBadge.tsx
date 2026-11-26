/** Badge for a queue item state, optionally with a count (used in the "by state" counts). */
import { Badge } from "@/components/ui/badge";
import type { QueueItemState } from "@/components/queue/api";

const VARIANTS: Record<QueueItemState, "default" | "secondary" | "destructive" | "outline" | "ghost"> = {
  running: "default",
  queued: "secondary",
  parked: "outline",
  failed: "destructive",
  done: "outline",
  cancelled: "ghost",
};

export function QueueStateBadge({ state, count }: { state: QueueItemState; count?: number }) {
  return (
    <Badge variant={VARIANTS[state] ?? "outline"}>
      {state}
      {count !== undefined ? `: ${count}` : ""}
    </Badge>
  );
}
