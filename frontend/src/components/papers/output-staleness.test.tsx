/**
 * Per-output staleness tests (PP polish round; design §6.5, §9.1): the paper page marks each
 * analysis output individually from `PaperDetail.analysis_outputs` instead of one global stale
 * banner — `AnalysisOutputBadge` next to each section (with the reason as its tooltip),
 * `StaleOutputsSummary` ("N of M analysis outputs are out of date") in the analysis card, and
 * `ReprocessAnalysisButton` re-running only the `analyze` step. Pure helpers
 * (`outputByName`/`staleOutputs`/`staleSummaryText`) are covered too.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  outputByName,
  staleOutputs,
  staleSummaryText,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import { AnalysisProgress } from "@/components/papers/analysis-progress";
import {
  AnalysisOutputBadge,
  ReprocessAnalysisButton,
  StaleOutputsSummary,
} from "@/components/papers/output-staleness";
import { installDomStubs, mockApi, ok } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

function renderWithClient(ui: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

function output(
  name: AnalysisOutputOut["name"],
  overrides: Partial<AnalysisOutputOut> = {},
): AnalysisOutputOut {
  return {
    name,
    exists: true,
    stale: false,
    changed: [],
    reason: null,
    ...overrides,
  } as AnalysisOutputOut;
}

const OUTPUTS: AnalysisOutputOut[] = [
  output("type"),
  output("summary", {
    stale: true,
    changed: ["prompt"],
    reason: "prompt v1 → v2",
  }),
  output("citation_types"),
  output("artifacts", {
    stale: true,
    changed: ["inputs"],
    reason: "1 artifact candidate(s) added since the last extraction",
  }),
  output("embeddings"),
];

describe("pure helpers", () => {
  it("outputByName finds one entry, staleOutputs filters, staleSummaryText summarizes", () => {
    expect(outputByName(OUTPUTS, "summary")?.reason).toBe("prompt v1 → v2");
    expect(outputByName(OUTPUTS, "embeddings")?.stale).toBe(false);
    expect(outputByName(null, "type")).toBeNull();
    expect(staleOutputs(OUTPUTS).map((o) => o.name)).toEqual(["summary", "artifacts"]);
    expect(staleSummaryText(OUTPUTS)).toBe("2 of 5 analysis outputs are out of date");
    expect(staleSummaryText([output("type")])).toBeNull();
    expect(staleSummaryText(undefined)).toBeNull();
  });
});

describe("AnalysisOutputBadge", () => {
  it("renders the marker with the reason as tooltip when the output is stale", () => {
    renderWithClient(
      <AnalysisOutputBadge
        output={output("summary", { stale: true, changed: ["prompt"], reason: "prompt v1 → v2" })}
      />,
    );
    const badge = screen.getByText("stale");
    expect(badge).toHaveAttribute("data-stale-output", "summary");
    expect(badge).toHaveAttribute("title", "prompt v1 → v2");
  });

  it("renders nothing when the output is current", () => {
    const { container } = renderWithClient(<AnalysisOutputBadge output={output("type")} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("falls back to the row-level stale flag when no per-output entry is available", () => {
    renderWithClient(<AnalysisOutputBadge stale />);
    expect(screen.getByText("stale")).toBeInTheDocument();
  });
});

describe("StaleOutputsSummary", () => {
  it("shows the compact count and one line per out-of-date output with its reason", () => {
    renderWithClient(<StaleOutputsSummary outputs={OUTPUTS} />);
    const summary = screen.getByTestId("stale-outputs-summary");
    expect(summary).toHaveTextContent("2 of 5 analysis outputs are out of date");
    expect(screen.getByText(/Summary: prompt v1 → v2/)).toBeInTheDocument();
    expect(
      screen.getByText(/Artifacts: 1 artifact candidate\(s\) added since the last extraction/),
    ).toBeInTheDocument();
  });

  it("renders nothing when everything is current", () => {
    const { container } = renderWithClient(
      <StaleOutputsSummary outputs={[output("type"), output("summary")]} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe("ReprocessAnalysisButton", () => {
  it("re-runs only the analyze step", async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "p1" }));
    renderWithClient(<ReprocessAnalysisButton paperId="p1" />);
    await userEvent.click(screen.getByRole("button", { name: /Re-run analysis/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "p1" } },
        body: { steps: ["analyze"] },
      }),
    );
  });

  it("surfaces a 409 (open queue item) as the button's error", async () => {
    mockApi.POST.mockResolvedValue({
      data: undefined,
      error: { detail: "paper already has an open queue item" },
      response: new Response(JSON.stringify({ detail: "paper already has an open queue item" }), {
        status: 409,
      }),
    });
    renderWithClient(<ReprocessAnalysisButton paperId="p1" />);
    await userEvent.click(screen.getByRole("button", { name: /Re-run analysis/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "paper already has an open queue item",
    );
  });
});

describe("AnalysisProgress — per-output stale state", () => {
  it("shows the compact per-output summary and the re-run action instead of the global banner", async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "p1" }));
    renderWithClient(<AnalysisProgress paperId="p1" status="stale" outputs={OUTPUTS} />);
    expect(screen.getByText("2 of 5 analysis outputs are out of date")).toBeInTheDocument();
    expect(screen.getByText(/Summary: prompt v1 → v2/)).toBeInTheDocument();
    expect(screen.queryByText(/reprocess to refresh them/i)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Re-run analysis/ }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "p1" } },
        body: { steps: ["analyze"] },
      }),
    );
  });

  it("keeps the generic banner when no per-output entries are available (older cached detail)", () => {
    renderWithClient(<AnalysisProgress paperId="p1" status="stale" />);
    expect(screen.getByText(/reprocess to refresh them/i)).toBeInTheDocument();
    expect(screen.queryByTestId("stale-outputs-summary")).not.toBeInTheDocument();
  });
});
