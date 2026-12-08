/**
 * Analysis helpers and the library's stale indicator (design §6.5): the sub-step order follows
 * `contracts.analysis.ANALYSIS_ORDER`; the stale indicator reads the cached paper detail. The
 * live sub-step is `use-paper-live.test.tsx`, its track `queue-status.test.tsx`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";

import { ANALYSIS_SUBSTEPS, ANALYSIS_SUBSTEP_LABELS, analysisSubstepIndex } from "@/components/papers/analysis";
import { AnalysisStaleIndicator } from "@/components/papers/analysis-progress";
import { installDomStubs, makeDetail } from "@/components/papers/test-mocks";
import { queryKeys } from "@/lib/query-keys";

function renderWithClient(ui: React.ReactElement, queryClient = new QueryClient()) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

beforeAll(() => {
  installDomStubs();
});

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

describe("AnalysisStaleIndicator (library rows)", () => {
  it("shows stale when the cached detail marks the analysis stale", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(
      queryKeys.papers.detail("p1"),
      makeDetail({ id: "p1", analysis_status: "stale" }),
    );
    renderWithClient(<AnalysisStaleIndicator paperId="p1" />, queryClient);
    expect(screen.getByText("stale")).toBeInTheDocument();
  });

  it("shows stale when the classification or summary row is stale", () => {
    const queryClient = new QueryClient();
    const detail = makeDetail({ id: "p1", analysis_status: "done" });
    detail.classification = {
      primary: { key: "method", name: "Method" },
      secondary: [],
      confidence: 0.9,
      rationale: null,
      source: "llm",
      stale: true,
    };
    queryClient.setQueryData(queryKeys.papers.detail("p1"), detail);
    renderWithClient(<AnalysisStaleIndicator paperId="p1" />, queryClient);
    expect(screen.getByText("stale")).toBeInTheDocument();
  });

  it("renders nothing when the analysis is current or the detail is not cached", () => {
    const queryClient = new QueryClient();
    queryClient.setQueryData(
      queryKeys.papers.detail("p1"),
      makeDetail({ id: "p1", analysis_status: "done" }),
    );
    const { container, rerender } = renderWithClient(
      <AnalysisStaleIndicator paperId="p1" />,
      queryClient,
    );
    expect(container).toBeEmptyDOMElement();
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <AnalysisStaleIndicator paperId="never-seen" />
      </QueryClientProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
