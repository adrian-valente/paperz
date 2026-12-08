/**
 * The pipeline as the Activity page shows it (A10): five steps in order, the analyze sub-steps
 * in order (mirrors the backend's `contracts.pipeline.PIPELINE_ORDER` and
 * `contracts.analysis.ANALYSIS_ORDER`), and the line that says where the running item is.
 */

export const PIPELINE_STEPS = [
  { key: "resolve", label: "Resolve" },
  { key: "pdf_search", label: "Find PDF" },
  { key: "parse", label: "Parse" },
  { key: "analyze", label: "Analyze" },
  { key: "explore", label: "Explore" },
] as const;

export const ANALYSIS_SUBSTEP_ORDER = [
  { key: "classify_type", label: "classify type" },
  { key: "summarize", label: "summarize" },
  { key: "label", label: "label" },
  { key: "check_references", label: "check references" },
  { key: "classify_citations", label: "classify citations" },
  { key: "extract_artifacts", label: "extract artifacts" },
  { key: "embed", label: "embed" },
] as const;

/** Index of a step in `PIPELINE_STEPS`, -1 when unknown (or not started). */
export function stepIndex(step: string | null | undefined): number {
  return PIPELINE_STEPS.findIndex((candidate) => candidate.key === step);
}

export function substepIndex(substep: string | null | undefined): number {
  return ANALYSIS_SUBSTEP_ORDER.findIndex((candidate) => candidate.key === substep);
}

/** "Analyze · summarize, step 2 of 7", "Find PDF", "Starting". */
export function describeStep(step: string | null | undefined, substep: string | null): string {
  const index = stepIndex(step);
  if (index < 0) return step == null || step === "" ? "Starting" : step;
  const label = PIPELINE_STEPS[index]!.label;
  if (step !== "analyze" || substep === null) return label;
  const sub = substepIndex(substep);
  if (sub < 0) return `${label} · ${substep.replaceAll("_", " ")}`;
  return `${label} · ${ANALYSIS_SUBSTEP_ORDER[sub]!.label}, step ${sub + 1} of ${ANALYSIS_SUBSTEP_ORDER.length}`;
}

/** How full the current step's bar is: the analyze sub-step's share, else a steady 45 %. */
export function currentStepFill(step: string | null | undefined, substep: string | null): number {
  if (step === "analyze" && substep !== null) {
    const sub = substepIndex(substep);
    if (sub >= 0) return (sub + 0.5) / ANALYSIS_SUBSTEP_ORDER.length;
  }
  return 0.45;
}
