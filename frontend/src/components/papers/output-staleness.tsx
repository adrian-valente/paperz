/**
 * Per-output staleness of the paper page (PP polish round; design §6.5, §9.1; sprint 5 A4).
 *
 * The API sends `PaperDetail.analysis_outputs`: one entry per analysis output (type, summary,
 * labels, reference checks, citation types, artifacts, embeddings), each with `stale`, the
 * `changed` inputs (prompt / taxonomy / model / inputs / missing) and a human-readable `reason`.
 * Sprint 5: staleness is one amber dot on the row it affects (`staleRowLabel`), and inside the
 * row a quiet note with the reason and a re-run of that output only
 * (`POST /papers/{id}/reprocess {steps: ["analyze"], substeps: [<its sub-step>]}`). The Analysis
 * row lists every output with its state and re-runs the stale ones.
 */

import { CheckIcon, RotateCwIcon } from "lucide-react";

import {
  ANALYSIS_OUTPUT_LABELS,
  OUTPUT_SUBSTEP,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import { LINK, SMALL_BUTTON } from "@/components/papers/paper-ui";
import { useReprocessPaper } from "@/components/papers/use-papers";
import { StaleDot } from "@/components/primitives/status-dot";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";

const DEFAULT_STALE_TITLE = "The taxonomy, prompt or model changed since this output was written";

/**
 * The small amber "out of date" tag of one analysis output, next to what it affects. Renders
 * nothing when the output is current (or unknown). `stale` is the row-level fallback flag (e.g.
 * `classification.stale`) used when no per-output entry is available.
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
  return (
    <span
      className="inline-flex h-5 items-center gap-1.5 rounded-xs bg-amber-soft px-[7px] text-[0.6875rem] font-semibold text-amber-ink"
      title={output?.reason ?? DEFAULT_STALE_TITLE}
      data-stale-output={output?.name ?? undefined}
    >
      out of date
    </span>
  );
}

/** Re-runs one analysis output (its analyze sub-step only). */
export function ReprocessOutputButton({
  paperId,
  output,
  className,
}: {
  paperId: string;
  output: AnalysisOutputOut;
  className?: string;
}) {
  const reprocess = useReprocessPaper(paperId);
  const label = ANALYSIS_OUTPUT_LABELS[output.name];
  return (
    <>
      <button
        type="button"
        className={cn(LINK, className)}
        disabled={reprocess.isPending || reprocess.isSuccess}
        aria-label={`Re-run ${label.toLowerCase()}`}
        title={`Re-run only the ${label.toLowerCase()} (the analyze sub-step that writes it)`}
        onClick={() => reprocess.mutate({ steps: ["analyze"], substeps: [OUTPUT_SUBSTEP[output.name]] })}
      >
        {reprocess.isSuccess ? "Queued" : "Re-run"}
      </button>
      {reprocess.isError && (
        <span className="text-xs text-danger" role="alert">
          {reprocess.error.message}
        </span>
      )}
    </>
  );
}

/** "● Out of date: <reason> · Re-run", inside the row whose output is stale. */
export function StaleOutputNote({
  paperId,
  output,
  className,
}: {
  paperId: string;
  output: AnalysisOutputOut | null | undefined;
  className?: string;
}) {
  if (output?.stale !== true) return null;
  return (
    <p
      className={cn("flex flex-wrap items-center gap-x-2 gap-y-1 text-[0.78125rem] text-amber-ink", className)}
      data-stale-output={output.name}
    >
      <StaleDot label={`${ANALYSIS_OUTPUT_LABELS[output.name]} out of date`} />
      <span>
        {ANALYSIS_OUTPUT_LABELS[output.name]} out of date{output.reason ? `: ${output.reason}` : ""}
      </span>
      <ReprocessOutputButton paperId={paperId} output={output} />
    </p>
  );
}

/** Every analysis output with its state; stale ones with their reason and a re-run. */
export function AnalysisOutputsList({
  paperId,
  outputs,
}: {
  paperId: string;
  outputs: AnalysisOutputOut[] | null | undefined;
}) {
  const all = outputs ?? [];
  if (all.length === 0) return null;
  return (
    <ul className="grid grid-cols-1 gap-x-4 gap-y-1 text-[0.78125rem] text-ink-2 sm:grid-cols-2" data-testid="analysis-outputs">
      {all.map((output) => (
        <li key={output.name} className="flex min-w-0 items-center gap-1.5" data-stale-output={output.stale ? output.name : undefined}>
          {output.stale ? (
            <StaleDot label="Out of date" className="mx-[2.5px]" />
          ) : output.exists ? (
            <CheckIcon aria-hidden className="size-3 shrink-0 text-accent-text" />
          ) : (
            <span aria-hidden className="mx-[2.5px] inline-block size-[7px] shrink-0 rounded-full shadow-[inset_0_0_0_1.5px_var(--color-ink-3)]" />
          )}
          <span className={cn("truncate", output.stale && "text-amber-ink")} title={output.reason ?? undefined}>
            {ANALYSIS_OUTPUT_LABELS[output.name]}
            {output.stale ? " · out of date" : output.exists ? "" : " · not written yet"}
          </span>
          {output.stale && <ReprocessOutputButton paperId={paperId} output={output} className="shrink-0" />}
        </li>
      ))}
    </ul>
  );
}

/**
 * Re-runs the analysis step (`{steps: ["analyze"]}`): the analyze sub-steps skip the outputs that
 * are already current, so only the out-of-date ones are redone. A 409 (the paper already has an
 * open queue item) is surfaced under the button.
 */
export function ReprocessAnalysisButton({ paperId }: { paperId: string }) {
  const reprocess = useReprocessPaper(paperId);
  return (
    <div className="flex flex-col items-end gap-1">
      <Button
        type="button"
        variant="outline"
        className={SMALL_BUTTON}
        disabled={reprocess.isPending}
        title="Re-run only the analysis step; outputs that are already current are skipped"
        onClick={() => reprocess.mutate({ steps: ["analyze"] })}
      >
        <RotateCwIcon aria-hidden />
        Re-run analysis
      </Button>
      {reprocess.isError && (
        <span className="text-xs text-danger" role="alert">
          {reprocess.error.message}
        </span>
      )}
    </div>
  );
}
