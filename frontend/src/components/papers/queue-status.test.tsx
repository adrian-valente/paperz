/**
 * The Processing row's panel (design §6.7): the paper and PDF status, the queue item (state,
 * step, position, priority, depth, kind, attempts, times, last error), the live analyze sub-step
 * track, and the actions: Run next for a queued item, Retry for a failed one, Reprocess.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AnalysisSubstepTrack, ProcessingPanel } from "@/components/papers/queue-status";
import {
  EMPTY_QUEUE_OVERVIEW,
  installDomStubs,
  makeDetail,
  mockApi,
  ok,
} from "@/components/papers/test-mocks";
import type { PaperQueueStatus } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockApi.GET.mockImplementation(() => Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW)));
});

function makeQueue(overrides: Partial<PaperQueueStatus> = {}): PaperQueueStatus {
  return {
    item_id: "item-9",
    kind: "process",
    state: "queued",
    current_step: null,
    priority: 40,
    depth: 1,
    position: 3,
    attempts: 0,
    last_error: null,
    enqueued_at: "2026-11-25T17:45:00Z",
    started_at: null,
    ...overrides,
  };
}

function renderWithClient(ui: React.ReactElement, queryClient = new QueryClient()) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe("ProcessingPanel", () => {
  it("says nothing is queued, with the paper and PDF status and Reprocess", () => {
    renderWithClient(<ProcessingPanel paper={makeDetail({ queue: null, status: "ready", pdf_status: "found" })} substep={null} />);
    const panel = screen.getByTestId("processing-panel");
    expect(within(panel).getByText("Ready")).toBeInTheDocument();
    expect(within(panel).getByText("Found")).toBeInTheDocument();
    expect(within(panel).getByText(/Nothing queued/)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: "Reprocess" })).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });

  it("lists the queued item and moves it to the front with Run next", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    renderWithClient(<ProcessingPanel paper={makeDetail({ id: "p1", queue: makeQueue({ position: 3 }) })} substep={null} />);
    const panel = screen.getByTestId("processing-panel");
    expect(within(panel).getByText("Queued")).toBeInTheDocument();
    expect(within(panel).getByText("#3 pending")).toBeInTheDocument();
    expect(within(panel).getByText("Priority").nextElementSibling).toHaveTextContent("40");
    expect(within(panel).getByText("Kind").nextElementSibling).toHaveTextContent("Process");
    await userEvent.click(within(panel).getByRole("button", { name: "Run next" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: { priority: 101 },
      }),
    );
  });

  it("shows a failed item's attempts and last error with Retry", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    renderWithClient(
      <ProcessingPanel
        paper={makeDetail({ queue: makeQueue({ state: "failed", attempts: 3, position: null, last_error: "corrupt PDF" }) })}
        substep={null}
      />,
    );
    const panel = screen.getByTestId("processing-panel");
    expect(within(panel).getByText("Attempts").nextElementSibling).toHaveTextContent("3");
    expect(within(panel).getByText("corrupt PDF")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: {},
      }),
    );
  });

  it("shows the analyze sub-step track while analyze runs", () => {
    renderWithClient(
      <ProcessingPanel
        paper={makeDetail({ queue: makeQueue({ state: "running", current_step: "analyze", position: null, started_at: "2026-12-07T10:00:00Z" }) })}
        substep="label"
      />,
    );
    expect(screen.getByTestId("analysis-substeps")).toBeInTheDocument();
    expect(screen.getByText("Started")).toBeInTheDocument();
  });
});

describe("AnalysisSubstepTrack", () => {
  it("marks the sub-steps before the running one done, the running one, and the rest to do", () => {
    render(<AnalysisSubstepTrack substep="check_references" />);
    const states = [...screen.getByTestId("analysis-substeps").querySelectorAll("li")].map((item) => [
      item.getAttribute("data-substep"),
      item.getAttribute("data-state"),
    ]);
    expect(states).toEqual([
      ["classify_type", "done"],
      ["summarize", "done"],
      ["label", "done"],
      ["check_references", "running"],
      ["classify_citations", "todo"],
      ["extract_artifacts", "todo"],
      ["embed", "todo"],
    ]);
    expect(screen.getByText("(running)", { exact: false })).toBeInTheDocument();
  });
});
