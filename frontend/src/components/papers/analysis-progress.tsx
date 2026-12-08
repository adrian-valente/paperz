/**
 * The library table's analysis-stale indicator (design §6.5). On the paper page, sprint 5 moved
 * the analysis state to the Analysis row (`analysis-panel.tsx`), the live sub-step track to the
 * Processing row (`AnalysisSubstepTrack` in `queue-status.tsx`) and the running sub-step to the
 * status line.
 */

import { isAnalysisStale, useCachedPaperDetail } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";

/**
 * The library table's "analysis stale" indicator: a small badge shown on a row when its paper
 * detail (from the query cache — the paper page owns the actual fetch) marks the analysis
 * outputs stale. `GET /papers` list rows do not carry a stale flag, so the indicator appears
 * for papers whose detail is already cached.
 */
export function AnalysisStaleIndicator({ paperId }: { paperId: string }) {
  const detail = useCachedPaperDetail(paperId);
  if (!isAnalysisStale(detail.data)) return null;
  return (
    <Badge
      variant="outline"
      className="border-amber-500/50 text-amber-700 dark:text-amber-400"
      title="The taxonomy, prompt or model changed since this paper's analysis outputs were written"
    >
      stale
    </Badge>
  );
}
