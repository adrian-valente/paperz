/**
 * Analysis status badge and live analysis progress on the paper page (design §6.5, §9.4;
 * planning T23). The sub-step order mirrors `contracts.analysis.ANALYSIS_ORDER`; while the
 * `analyze` step runs, `analysis.substep` SSE events (`contracts.events.AnalysisProgress`)
 * drive the progress list live, and `queryKeysForEvent` invalidates the paper detail so the
 * classification/summary/artifacts refresh as sub-steps land.
 *
 * PP polish round: instead of one global stale banner, the stale state shows the compact
 * per-output summary ("N of M analysis outputs are out of date", from
 * `PaperDetail.analysis_outputs`) plus a "Re-run analysis" action that re-runs only the
 * `analyze` step — current outputs are skipped automatically by the sub-steps.
 */

import { useState } from "react";

import {
  ANALYSIS_SUBSTEPS,
  ANALYSIS_SUBSTEP_LABELS,
  analysisSubstepIndex,
  staleOutputs,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import {
  ReprocessAnalysisButton,
  StaleOutputsSummary,
} from "@/components/papers/output-staleness";
import {
  isAnalysisStale,
  useCachedPaperDetail,
  type AnalysisStatus,
} from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useEvents } from "@/lib/use-events";
import { CheckIcon, CircleIcon, LoaderCircleIcon } from "lucide-react";

const STATUS_META: Record<AnalysisStatus, { label: string; className: string }> = {
  not_started: { label: "Not analyzed", className: "text-muted-foreground" },
  running: { label: "Analyzing", className: "border-blue-500/40 text-blue-700 dark:text-blue-400" },
  done: { label: "Analysis done", className: "border-green-600/40 bg-green-600/10 text-green-700 dark:text-green-400" },
  stale: { label: "Analysis stale", className: "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400" },
  failed: { label: "Analysis failed", className: "border-destructive/50 text-destructive" },
};

export function AnalysisStatusBadge({ status }: { status: AnalysisStatus }) {
  const meta = STATUS_META[status] ?? STATUS_META.not_started;
  return (
    <Badge variant="outline" className={meta.className} data-analysis-status={status}>
      {meta.label}
    </Badge>
  );
}

export function AnalysisProgress({
  paperId,
  status,
  outputs,
}: {
  paperId: string;
  status: AnalysisStatus;
  /** The paper detail's per-output staleness (`analysis_outputs`); drives the stale summary. */
  outputs?: AnalysisOutputOut[] | null;
}) {
  const [currentSubstep, setCurrentSubstep] = useState<string | null>(null);

  useEvents({
    onEvent: (event) => {
      if (event.type === "analysis.substep" && event.paper_id === paperId) {
        setCurrentSubstep(event.substep);
      }
    },
  });

  const currentIndex = currentSubstep != null ? analysisSubstepIndex(currentSubstep) : -1;
  const running = status === "running";
  const hasStaleOutputs = staleOutputs(outputs).length > 0;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Analysis
          <AnalysisStatusBadge status={status} />
        </CardTitle>
      </CardHeader>
      <CardContent>
        {status === "not_started" && (
          <p className="text-sm text-muted-foreground">
            This paper has not been analyzed yet. Reprocess it to parse the PDF and run the LLM
            analysis.
          </p>
        )}
        {status === "failed" && (
          <p className="text-sm text-destructive">
            The last analysis run failed. Reprocess the paper to retry.
          </p>
        )}
        {status === "stale" && (
          <div className="flex flex-col gap-2">
            {hasStaleOutputs ? (
              <>
                <StaleOutputsSummary outputs={outputs} />
                <ReprocessAnalysisButton paperId={paperId} />
              </>
            ) : (
              <p className="text-sm text-muted-foreground">
                The taxonomy, prompt or model changed since these outputs were written — reprocess
                to refresh them. Human overrides are kept.
              </p>
            )}
          </div>
        )}
        {(running || status === "done") && (
          <ol className="flex flex-col gap-1.5" data-testid="analysis-substeps">
            {ANALYSIS_SUBSTEPS.map((substep, index) => {
              const done = status === "done" || (running && currentIndex > index);
              const current = running && currentIndex === index;
              return (
                <li key={substep} className="flex items-center gap-2 text-sm" data-substep={substep}>
                  {done ? (
                    <CheckIcon className="size-4 text-green-600 dark:text-green-400" aria-hidden />
                  ) : current ? (
                    <LoaderCircleIcon
                      className="size-4 animate-spin text-blue-600 dark:text-blue-400"
                      aria-hidden
                    />
                  ) : (
                    <CircleIcon className="size-4 text-muted-foreground/50" aria-hidden />
                  )}
                  <span className={done ? "text-muted-foreground" : current ? "" : "text-muted-foreground"}>
                    {ANALYSIS_SUBSTEP_LABELS[substep] ?? substep}
                  </span>
                  {current && <span className="text-xs text-muted-foreground">running…</span>}
                </li>
              );
            })}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}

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
