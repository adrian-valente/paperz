/**
 * Per-output staleness markers of the paper page (PP polish round; design §6.5, §9.1).
 *
 * The API sends `PaperDetail.analysis_outputs`: one entry per `analyze` sub-step (type,
 * summary, citation types, artifacts, embeddings), each with `stale`, the `changed` inputs
 * (prompt / taxonomy / model / inputs / missing) and a human-readable `reason`. The markers
 * replace the single global stale banner: each section of the paper page shows its own small
 * marker when only its output is out of date (e.g. after one prompt edit), and the analysis card
 * shows a compact summary ("2 of 5 analysis outputs are out of date") plus a re-run action that
 * re-runs only the `analyze` step — the sub-steps skip the outputs that are already current.
 */

import { RotateCwIcon } from "lucide-react";

import {
  ANALYSIS_OUTPUT_LABELS,
  staleOutputs,
  staleSummaryText,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import { useReprocessPaper } from "@/components/papers/use-papers";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

const STALE_BADGE_CLASS =
  "border-amber-500/50 bg-amber-500/10 text-amber-700 dark:text-amber-400";

const DEFAULT_STALE_TITLE =
  "The taxonomy, prompt or model changed since this output was written";

/**
 * The small amber "stale" marker of one analysis output, shown next to its section. Renders
 * nothing when the output is current (or unknown). `stale` is the row-level fallback flag (e.g.
 * `classification.stale`) used when no per-output entry is available; `output.reason` then
 * explains which input changed.
 */
export function AnalysisOutputBadge({
  output,
  stale,
}: {
  output?: AnalysisOutputOut | null;
  /** Row-level stale flag used when `output` is not provided (older cached details). */
  stale?: boolean;
}) {
  if (output?.stale !== true && stale !== true) return null;
  const title = output?.reason ?? DEFAULT_STALE_TITLE;
  return (
    <Badge
      variant="outline"
      className={STALE_BADGE_CLASS}
      title={title}
      data-stale-output={output?.name ?? undefined}
    >
      stale
    </Badge>
  );
}

/**
 * The compact summary line of the analysis card: "N of M analysis outputs are out of date",
 * listing each out-of-date output with its reason. Returns null when everything is current.
 */
export function StaleOutputsSummary({
  outputs,
}: {
  outputs: AnalysisOutputOut[] | null | undefined;
}) {
  const stale = staleOutputs(outputs);
  if (stale.length === 0) return null;
  const text = staleSummaryText(outputs);
  return (
    <div className="flex flex-col gap-1" data-testid="stale-outputs-summary">
      <p className="text-sm text-muted-foreground">{text}</p>
      <ul className="flex flex-col gap-0.5">
        {stale.map((output) => (
          <li
            key={output.name}
            className="text-xs text-amber-700 dark:text-amber-400"
            data-stale-output={output.name}
          >
            {ANALYSIS_OUTPUT_LABELS[output.name]}: {output.reason ?? "out of date"}
          </li>
        ))}
      </ul>
    </div>
  );
}

/**
 * The reprocess action of a stale output: re-runs only the `analyze` step
 * (`POST /papers/{id}/reprocess {steps: ["analyze"]}`). The analyze sub-steps skip the outputs
 * that are already current, so only the out-of-date ones are redone. A 409 (the paper already
 * has an open queue item) is surfaced as the button's error.
 */
export function ReprocessAnalysisButton({ paperId }: { paperId: string }) {
  const reprocess = useReprocessPaper(paperId);
  return (
    <div className="flex flex-col items-start gap-1">
      <Button
        variant="outline"
        size="sm"
        disabled={reprocess.isPending}
        title="Re-run only the analysis step — outputs that are already current are skipped"
        onClick={() => reprocess.mutate({ steps: ["analyze"] })}
      >
        <RotateCwIcon className="size-4" aria-hidden />
        Re-run analysis
      </Button>
      {reprocess.isError && (
        <span className="text-xs text-destructive" role="alert">
          {reprocess.error.message}
        </span>
      )}
    </div>
  );
}
