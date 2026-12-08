/**
 * The paper page's live subscription (SSE, design §9.4), on the app's one stream: the root layout
 * opens it, invalidates queries by event type and publishes every event to `useLiveEvent`. This
 * adds what only the paper page needs:
 *
 * - every `queue.item` / `queue.step` event refreshes this paper's detail (its queue position
 *   shifts when other papers' items are claimed or bumped, so not only its own events count);
 * - `analysis.substep` events of this paper give the sub-step the status line and the
 *   Processing row show while `analyze` runs, keyed by the queue item so a previous run's
 *   sub-step is never shown for a new item.
 *
 * One subscription for the whole page (the status line, the Processing and Analysis rows read the
 * result), and no `EventSource` of its own.
 */

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";

import type { PaperQueueStatus } from "@/components/papers/use-papers";
import { useLiveEvent } from "@/components/layout/live-events";
import { queryKeys } from "@/lib/query-keys";

export interface PaperLiveState {
  /** The running `analyze` sub-step of the paper's current queue item, or null. */
  substep: string | null;
}

export function usePaperLive(paperId: string, queue: PaperQueueStatus | null): PaperLiveState {
  const queryClient = useQueryClient();
  const [substepFor, setSubstepFor] = useState<{ itemId: string; substep: string } | null>(null);

  useLiveEvent((event) => {
    if (event.type === "queue.item" || event.type === "queue.step") {
      void queryClient.invalidateQueries({ queryKey: queryKeys.papers.detail(paperId) });
      if (event.paper_id === paperId) {
        if (event.type === "queue.item" && event.state !== "running") setSubstepFor(null);
        if (event.type === "queue.step" && event.step !== "analyze") setSubstepFor(null);
      }
    }
    if (event.type === "analysis.substep" && event.paper_id === paperId) {
      setSubstepFor({ itemId: event.item_id, substep: event.substep });
    }
  });

  const analyzing = queue?.state === "running" && queue.current_step === "analyze";
  const substep =
    analyzing && substepFor !== null && substepFor.itemId === queue.item_id ? substepFor.substep : null;
  return { substep };
}
