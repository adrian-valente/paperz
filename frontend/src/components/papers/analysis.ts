/**
 * Pure helpers for the sprint-2 analysis UI (design §6.5; planning T23), kept out of the
 * component files so those only export components. The sub-step order mirrors
 * `contracts.analysis.ANALYSIS_ORDER` (backend), which publishes the `analysis.substep` SSE
 * events consumed on the paper page.
 */

import type { components } from "@/api/schema";

/** The analyze sub-steps in execution order. */
export const ANALYSIS_SUBSTEPS: readonly string[] = [
  "classify_type",
  "summarize",
  "check_references",
  "classify_citations",
  "extract_artifacts",
  "embed",
];

export const ANALYSIS_SUBSTEP_LABELS: Record<string, string> = {
  classify_type: "Classify paper type",
  summarize: "Summarize",
  check_references: "Check references",
  classify_citations: "Classify citations",
  extract_artifacts: "Extract artifacts",
  embed: "Embed",
};

/** Index of a sub-step name in `ANALYSIS_SUBSTEPS`, or -1 when unknown. */
export function analysisSubstepIndex(name: string): number {
  return ANALYSIS_SUBSTEPS.indexOf(name);
}

// --- per-output staleness (PP polish round; `PaperDetail.analysis_outputs`) ----------------

export type AnalysisOutputOut = components["schemas"]["AnalysisOutputOut"];
export type AnalysisOutputName = components["schemas"]["AnalysisOutputName"];

/** The analysis outputs in API order, with their display labels. */
export const ANALYSIS_OUTPUTS: readonly { name: AnalysisOutputName; label: string }[] = [
  { name: "type", label: "Type classification" },
  { name: "summary", label: "Summary" },
  { name: "labels", label: "Labels" },
  { name: "reference_checks", label: "Reference checks" },
  { name: "citation_types", label: "Citation types" },
  { name: "artifacts", label: "Artifacts" },
  { name: "embeddings", label: "Embeddings" },
];

export const ANALYSIS_OUTPUT_LABELS: Record<AnalysisOutputName, string> = Object.fromEntries(
  ANALYSIS_OUTPUTS.map(({ name, label }) => [name, label]),
) as Record<AnalysisOutputName, string>;

/** Find one output's entry in a paper detail's `analysis_outputs`. */
export function outputByName(
  outputs: AnalysisOutputOut[] | null | undefined,
  name: AnalysisOutputName,
): AnalysisOutputOut | null {
  return outputs?.find((output) => output.name === name) ?? null;
}

/** The outputs that exist but are out of date. */
export function staleOutputs(outputs: AnalysisOutputOut[] | null | undefined): AnalysisOutputOut[] {
  return (outputs ?? []).filter((output) => output.stale);
}

/**
 * The compact per-output staleness summary ("2 of 5 analysis outputs are out of date"), or null
 * when every output is current. This replaces the single global stale banner.
 */
export function staleSummaryText(
  outputs: AnalysisOutputOut[] | null | undefined,
): string | null {
  const stale = staleOutputs(outputs);
  if (stale.length === 0) return null;
  const total = outputs?.length ?? 0;
  return `${stale.length} of ${total} analysis outputs are out of date`;
}
