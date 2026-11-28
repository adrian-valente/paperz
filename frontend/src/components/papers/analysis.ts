/**
 * Pure helpers for the sprint-2 analysis UI (design §6.5; planning T23), kept out of the
 * component files so those only export components. The sub-step order mirrors
 * `contracts.analysis.ANALYSIS_ORDER` (backend), which publishes the `analysis.substep` SSE
 * events consumed on the paper page.
 */

/** The analyze sub-steps in execution order. */
export const ANALYSIS_SUBSTEPS: readonly string[] = [
  "classify_type",
  "summarize",
  "classify_citations",
  "extract_artifacts",
  "embed",
];

export const ANALYSIS_SUBSTEP_LABELS: Record<string, string> = {
  classify_type: "Classify paper type",
  summarize: "Summarize",
  classify_citations: "Classify citations",
  extract_artifacts: "Extract artifacts",
  embed: "Embed",
};

/** Index of a sub-step name in `ANALYSIS_SUBSTEPS`, or -1 when unknown. */
export function analysisSubstepIndex(name: string): number {
  return ANALYSIS_SUBSTEPS.indexOf(name);
}
