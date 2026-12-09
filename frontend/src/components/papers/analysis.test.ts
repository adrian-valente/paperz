/**
 * Analysis helpers (design §6.5): the sub-step order follows `contracts.analysis.ANALYSIS_ORDER`;
 * `isAnalysisStale` decides the library row's stale dot from the cached paper detail. The live
 * sub-step is `use-paper-live.test.tsx`, its track `queue-status.test.tsx`.
 */
import { ANALYSIS_SUBSTEPS, ANALYSIS_SUBSTEP_LABELS, analysisSubstepIndex } from "@/components/papers/analysis";
import { makeDetail } from "@/components/papers/test-mocks";
import { isAnalysisStale } from "@/components/papers/use-papers";

describe("analysisSubstepIndex", () => {
  it("maps sub-step names to their order (ANALYSIS_ORDER, seven sub-steps) and unknown names to -1", () => {
    expect(ANALYSIS_SUBSTEPS).toEqual([
      "classify_type",
      "summarize",
      "label",
      "check_references",
      "classify_citations",
      "extract_artifacts",
      "embed",
    ]);
    expect(analysisSubstepIndex("summarize")).toBe(1);
    expect(analysisSubstepIndex("label")).toBe(2);
    expect(analysisSubstepIndex("embed")).toBe(6);
    expect(analysisSubstepIndex("nope")).toBe(-1);
    for (const substep of ANALYSIS_SUBSTEPS) expect(ANALYSIS_SUBSTEP_LABELS[substep]).toBeTruthy();
  });
});

describe("isAnalysisStale", () => {
  it("is true when the detail marks the analysis stale", () => {
    expect(isAnalysisStale(makeDetail({ id: "p1", analysis_status: "stale" }))).toBe(true);
  });

  it("is true when the classification or summary row is stale", () => {
    const detail = makeDetail({ id: "p1", analysis_status: "done" });
    detail.classification = {
      primary: { key: "method", name: "Method" },
      secondary: [],
      confidence: 0.9,
      rationale: null,
      source: "llm",
      stale: true,
    };
    expect(isAnalysisStale(detail)).toBe(true);
  });

  it("is false when the analysis is current or the detail is not cached", () => {
    expect(isAnalysisStale(makeDetail({ id: "p1", analysis_status: "done" }))).toBe(false);
    expect(isAnalysisStale(undefined)).toBe(false);
  });
});
