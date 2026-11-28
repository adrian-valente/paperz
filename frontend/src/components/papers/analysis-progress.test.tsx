/**
 * Analysis status + live progress tests (design §6.5, §9.4; planning T23): the sub-step list
 * follows `contracts.analysis.ANALYSIS_ORDER` and is driven live by `analysis.substep` SSE
 * events for this paper only; each `AnalysisStatus` renders its badge and message; the
 * library's stale indicator reads the cached paper detail.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";

import { ANALYSIS_SUBSTEPS, analysisSubstepIndex } from "@/components/papers/analysis";
import {
  AnalysisProgress,
  AnalysisStaleIndicator,
  AnalysisStatusBadge,
} from "@/components/papers/analysis-progress";
import { installDomStubs, makeDetail } from "@/components/papers/test-mocks";
import type { AnalysisStatus } from "@/components/papers/use-papers";
import { queryKeys } from "@/lib/query-keys";

/** Minimal EventSource stand-in (same approach as `use-events.test.tsx`). */
class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>();
  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }
  addEventListener(type: string, callback: (ev: MessageEvent) => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(callback);
    this.listeners.set(type, set);
  }
  removeEventListener(): void {}
  close(): void {}
  emit(type: string, data: unknown): void {
    const message = { data: JSON.stringify(data) } as MessageEvent;
    for (const callback of this.listeners.get(type) ?? []) callback(message);
  }
}

function renderWithClient(ui: React.ReactElement, queryClient = new QueryClient()) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  MockEventSource.instances = [];
  vi.stubGlobal("EventSource", MockEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("analysisSubstepIndex", () => {
  it("maps sub-step names to their order and unknown names to -1", () => {
    expect(ANALYSIS_SUBSTEPS).toEqual([
      "classify_type",
      "summarize",
      "classify_citations",
      "extract_artifacts",
      "embed",
    ]);
    expect(analysisSubstepIndex("summarize")).toBe(1);
    expect(analysisSubstepIndex("embed")).toBe(4);
    expect(analysisSubstepIndex("nope")).toBe(-1);
  });
});

describe("AnalysisStatusBadge", () => {
  it.each([
    ["not_started", "Not analyzed"],
    ["running", "Analyzing"],
    ["done", "Analysis done"],
    ["stale", "Analysis stale"],
    ["failed", "Analysis failed"],
  ] as [AnalysisStatus, string][])('renders "%s" as "%s"', (status, label) => {
    renderWithClient(<AnalysisStatusBadge status={status} />);
    expect(screen.getByText(label)).toHaveAttribute("data-analysis-status", status);
  });
});

describe("AnalysisProgress", () => {
  it("drives the sub-step list live from analysis.substep events for this paper", async () => {
    renderWithClient(<AnalysisProgress paperId="p1" status="running" />);
    // one SSE connection from the component (the root layout's stream is separate)
    const source = MockEventSource.instances[0];
    expect(source).toBeDefined();
    if (source === undefined) return;

    act(() => {
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "i1",
        paper_id: "p1",
        substep: "summarize",
      });
    });
    const substeps = screen.getByTestId("analysis-substeps");
    const summarize = within(substeps).getByText("Summarize").closest("li") as HTMLElement;
    expect(within(summarize).getByText("running…")).toBeInTheDocument();
    const classifyType = within(substeps).getByText("Classify paper type").closest("li") as HTMLElement;
    // classify_type is before the current sub-step → done (green check)
    expect(classifyType.querySelector("svg")?.className.baseVal).toContain("text-green-600");

    act(() => {
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "i1",
        paper_id: "p1",
        substep: "classify_citations",
      });
    });
    const classifyCitations = within(substeps)
      .getByText("Classify citations")
      .closest("li") as HTMLElement;
    expect(within(classifyCitations).getByText("running…")).toBeInTheDocument();
    expect(within(summarize).queryByText("running…")).not.toBeInTheDocument();
  });

  it("ignores analysis.substep events of other papers", () => {
    renderWithClient(<AnalysisProgress paperId="p1" status="running" />);
    const source = MockEventSource.instances[0];
    if (source === undefined) throw new Error("no EventSource instance");
    act(() => {
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "i1",
        paper_id: "other-paper",
        substep: "embed",
      });
    });
    expect(screen.queryByText("running…")).not.toBeInTheDocument();
  });

  it("shows every sub-step done when the analysis is done", () => {
    renderWithClient(<AnalysisProgress paperId="p1" status="done" />);
    const substeps = screen.getByTestId("analysis-substeps");
    for (const substep of ANALYSIS_SUBSTEPS) {
      const li = within(substeps).getByText(
        { classify_type: "Classify paper type", summarize: "Summarize", classify_citations: "Classify citations", extract_artifacts: "Extract artifacts", embed: "Embed" }[substep] ?? substep,
      ).closest("li") as HTMLElement;
      expect(li.querySelector("svg")?.className.baseVal).toContain("text-green-600");
    }
  });

  it("explains the stale and failed states", () => {
    const { rerender } = renderWithClient(<AnalysisProgress paperId="p1" status="stale" />);
    expect(screen.getByText(/reprocess to refresh them/i)).toBeInTheDocument();
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <AnalysisProgress paperId="p1" status="failed" />
      </QueryClientProvider>,
    );
    expect(screen.getByText(/last analysis run failed/i)).toBeInTheDocument();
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
