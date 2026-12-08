/**
 * Pure helpers for the sprint-2 analysis UI (design §6.5; planning T23), kept out of the
 * component files so those only export components. The sub-step order mirrors
 * `contracts.analysis.ANALYSIS_ORDER` (backend), which publishes the `analysis.substep` SSE
 * events consumed on the paper page.
 */

import type { components } from "@/api/schema";

export type AnalysisSubstepName = components["schemas"]["AnalysisSubstepName"];
export type StepName = components["schemas"]["StepName"];

/** The analyze sub-steps in execution order (`ANALYSIS_ORDER`, seven sub-steps). */
export const ANALYSIS_SUBSTEPS: readonly AnalysisSubstepName[] = [
  "classify_type",
  "summarize",
  "label",
  "check_references",
  "classify_citations",
  "extract_artifacts",
  "embed",
];

export const ANALYSIS_SUBSTEP_LABELS: Record<string, string> = {
  classify_type: "Classify paper type",
  summarize: "Summarize",
  label: "Label",
  check_references: "Check references",
  classify_citations: "Classify citations",
  extract_artifacts: "Extract artifacts",
  embed: "Embed",
};

/** What a running sub-step is working on, for the status line ("Analyzing · summary, step 2 of 7"). */
export const ANALYSIS_SUBSTEP_OBJECTS: Record<string, string> = {
  classify_type: "paper type",
  summarize: "summary",
  label: "labels",
  check_references: "reference check",
  classify_citations: "citation types",
  extract_artifacts: "links and files",
  embed: "embeddings",
};

/** Index of a sub-step name in `ANALYSIS_SUBSTEPS`, or -1 when unknown. */
export function analysisSubstepIndex(name: string): number {
  return (ANALYSIS_SUBSTEPS as readonly string[]).indexOf(name);
}

/** The pipeline steps in order, with the reprocess menu label and the status-line verb. */
export const PIPELINE_STEPS: readonly { step: StepName; label: string; running: string }[] = [
  { step: "resolve", label: "Resolve metadata", running: "Resolving metadata" },
  { step: "pdf_search", label: "Search PDF", running: "Searching for a PDF" },
  { step: "parse", label: "Parse (GROBID)", running: "Parsing the PDF" },
  { step: "analyze", label: "Analyze (LLM)", running: "Analyzing" },
  { step: "explore", label: "Explore references", running: "Exploring references" },
];

/** The status-line verb of a pipeline step ("Analyzing"), or the raw name for unknown steps. */
export function runningStepLabel(step: string | null | undefined): string {
  if (step == null) return "Starting";
  return PIPELINE_STEPS.find((entry) => entry.step === step)?.running ?? step;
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

/** The analyze sub-step that writes each output: re-running it refreshes just that output. */
export const OUTPUT_SUBSTEP: Record<AnalysisOutputName, AnalysisSubstepName> = {
  type: "classify_type",
  summary: "summarize",
  labels: "label",
  reference_checks: "check_references",
  citation_types: "classify_citations",
  artifacts: "extract_artifacts",
  embeddings: "embed",
};

/**
 * The amber-dot label of a page row fed by `names` ("Citation types out of date: the taxonomy
 * changed"), or `false` when all of them are current. Feeds `DisclosureRow.stale`.
 */
export function staleRowLabel(
  outputs: AnalysisOutputOut[] | null | undefined,
  names: readonly AnalysisOutputName[],
): string | false {
  const stale = staleOutputs(outputs).filter((output) => names.includes(output.name));
  if (stale.length === 0) return false;
  return stale
    .map((output) => {
      const label = `${ANALYSIS_OUTPUT_LABELS[output.name]} out of date`;
      return output.reason != null && output.reason !== "" ? `${label}: ${output.reason}` : label;
    })
    .join("; ");
}
