/**
 * Per-output staleness tests (PP polish round; design §6.5, §9.1; sprint 5 A4): each analysis
 * output is marked individually from `PaperDetail.analysis_outputs` — one amber dot on the page
 * row it affects (`staleRowLabel`), inside the row the reason and a re-run of that output only
 * (`StaleOutputNote`, `ReprocessOutputButton`: `{steps: ["analyze"], substeps: [<its sub-step>]}`),
 * every output in the Analysis row (`AnalysisOutputsList`), and `ReprocessAnalysisButton`
 * re-running the `analyze` step. Pure helpers are covered too.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  OUTPUT_SUBSTEP,
  outputByName,
  staleOutputs,
  staleRowLabel,
  type AnalysisOutputOut,
} from "@/components/papers/analysis";
import {
  AnalysisOutputBadge,
  AnalysisOutputsList,
  ReprocessAnalysisButton,
  StaleOutputNote,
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
  it("outputByName finds one entry, staleOutputs filters, staleRowLabel names the row's stale outputs", () => {
    expect(outputByName(OUTPUTS, "summary")?.reason).toBe("prompt v1 → v2");
    expect(outputByName(OUTPUTS, "embeddings")?.stale).toBe(false);
    expect(outputByName(null, "type")).toBeNull();
    expect(staleOutputs(OUTPUTS).map((o) => o.name)).toEqual(["summary", "artifacts"]);
    expect(staleRowLabel(OUTPUTS, ["summary"])).toBe("Summary out of date: prompt v1 → v2");
    expect(staleRowLabel(OUTPUTS, ["type", "embeddings"])).toBe(false);
    expect(staleRowLabel(undefined, ["summary"])).toBe(false);
    expect(OUTPUT_SUBSTEP.citation_types).toBe("classify_citations");
    expect(OUTPUT_SUBSTEP.labels).toBe("label");
  });
});

describe("AnalysisOutputBadge", () => {
  it("renders the marker with the reason as tooltip when the output is stale", () => {
    renderWithClient(
      <AnalysisOutputBadge
        output={output("summary", { stale: true, changed: ["prompt"], reason: "prompt v1 → v2" })}
      />,
    );
    const badge = screen.getByText("out of date");
    expect(badge).toHaveAttribute("data-stale-output", "summary");
    expect(badge).toHaveAttribute("title", "prompt v1 → v2");
  });

  it("renders nothing when the output is current", () => {
    const { container } = renderWithClient(<AnalysisOutputBadge output={output("type")} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("falls back to the row-level stale flag when no per-output entry is available", () => {
    renderWithClient(<AnalysisOutputBadge stale />);
    expect(screen.getByText("out of date")).toBeInTheDocument();
  });
});

describe("StaleOutputNote and ReprocessOutputButton", () => {
  it("says why the output is out of date and re-runs only its sub-step", async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "p1" }));
    renderWithClient(<StaleOutputNote paperId="p1" output={OUTPUTS[1]} />);
    expect(screen.getByText("Summary out of date: prompt v1 → v2")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Summary out of date" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Re-run summary" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "p1" } },
        body: { steps: ["analyze"], substeps: ["summarize"] },
      }),
    );
    expect(await screen.findByRole("button", { name: "Re-run summary" })).toHaveTextContent("Queued");
  });

  it("renders nothing for a current output", () => {
    const { container } = renderWithClient(<StaleOutputNote paperId="p1" output={output("type")} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("AnalysisOutputsList", () => {
  it("lists every output, the stale ones with a re-run", () => {
    renderWithClient(
      <AnalysisOutputsList paperId="p1" outputs={[...OUTPUTS, output("labels", { exists: false })]} />,
    );
    const list = screen.getByTestId("analysis-outputs");
    expect(list.querySelectorAll("li")).toHaveLength(6);
    expect(screen.getByText("Summary · out of date")).toHaveAttribute("title", "prompt v1 → v2");
    expect(screen.getByText("Labels · not written yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-run summary" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Re-run artifacts" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Re-run embeddings" })).not.toBeInTheDocument();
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

