/**
 * Reprocess menu tests (design §11; planning T23): the Processing row's Reprocess menu calls
 * `POST /api/v1/papers/{id}/reprocess` — "All steps" with `steps: null`, a single step with
 * `steps: [step]` — and surfaces a 409 (open queue item) as the menu's error.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ReprocessMenu } from "@/components/papers/reprocess-menu";
import { fail, installDomStubs, mockApi, ok } from "@/components/papers/test-mocks";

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

describe("ReprocessMenu", () => {
  it('"All steps" posts steps: null to the reprocess endpoint', async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "paper-1" }));
    renderWithClient(<ReprocessMenu paperId="paper-1" />);
    await userEvent.click(screen.getByRole("button", { name: /Reprocess/ }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "All steps" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "paper-1" } },
        body: { steps: null },
      }),
    );
  });

  it('a single step posts steps: [step]', async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "paper-1" }));
    renderWithClient(<ReprocessMenu paperId="paper-1" />);
    await userEvent.click(screen.getByRole("button", { name: /Reprocess/ }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "Analyze (LLM)" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/reprocess", {
        params: { path: { paper_id: "paper-1" } },
        body: { steps: ["analyze"] },
      }),
    );
  });

  it("offers every pipeline step", async () => {
    mockApi.POST.mockResolvedValue(ok({ id: "paper-1" }));
    renderWithClient(<ReprocessMenu paperId="paper-1" />);
    await userEvent.click(screen.getByRole("button", { name: /Reprocess/ }));
    for (const label of [
      "All steps",
      "Resolve metadata",
      "Search PDF",
      "Parse (GROBID)",
      "Analyze (LLM)",
      "Explore references",
    ]) {
      expect(await screen.findByRole("menuitem", { name: label })).toBeInTheDocument();
    }
  });

  it("shows the API error (e.g. 409 open queue item) inside the menu", async () => {
    mockApi.POST.mockResolvedValue(fail(409, "an open queue item already exists for this paper"));
    renderWithClient(<ReprocessMenu paperId="paper-1" />);
    await userEvent.click(screen.getByRole("button", { name: /Reprocess/ }));
    await userEvent.click(await screen.findByRole("menuitem", { name: "All steps" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "an open queue item already exists for this paper",
    );
  });
});
