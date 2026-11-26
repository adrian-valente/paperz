/**
 * Needs-PDF page tests (objective 4): papers in `needs_pdf` are listed sorted by the number of
 * in-library citing papers (fetched per paper via `citations?direction=in`), and each row has a
 * PDF upload that POSTs multipart to `/papers/{id}/pdf` with progress, success and error
 * states. API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/lib/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/lib/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const SEED = makeDetail({
  id: "seed-1",
  title: "Attention Is All You Need",
  status: "ready",
  pdf_status: "found",
  is_seed: true,
});
const PAYWALL_A = makeDetail({
  id: "paywall-a",
  title: "Alpha Paywalled Paper",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
});
const PAYWALL_B = makeDetail({
  id: "paywall-b",
  title: "Beta Paywalled Paper",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
});
const READY_REF = makeDetail({
  id: "ready-ref",
  title: "An Open Reference",
  status: "ready",
  pdf_status: "found",
  is_seed: false,
  min_depth: 1,
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

/** Rows of the needs-PDF table, in render order. */
async function tableRows(): Promise<HTMLElement[]> {
  const table = await screen.findByRole("table");
  return within(table)
    .getAllByRole("row")
    .slice(1); // drop the header row
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({
    papers: [SEED, PAYWALL_A, PAYWALL_B, READY_REF],
    citations: [
      // PAYWALL_A is cited by two in-library papers, PAYWALL_B by one.
      ["seed-1", "paywall-a", { kind: "library" }],
      ["ready-ref", "paywall-a", { kind: "library" }],
      ["seed-1", "paywall-b", { kind: "library" }],
    ],
  });
});

describe("NeedsPdfPage — list and sorting", () => {
  it("requests only needs_pdf papers and sorts them by in-library citing count", async () => {
    renderAt("/needs-pdf");
    await waitFor(() => {
      const listCalls = mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers");
      expect(listCalls.some((call) => {
        const query = (call[1] as { params: { query: Record<string, unknown> } }).params.query;
        return query.status === "needs_pdf";
      })).toBe(true);
    });
    // Both paywalled papers show up, the ready ones do not.
    expect(await screen.findByText("Alpha Paywalled Paper")).toBeInTheDocument();
    expect(screen.getByText("Beta Paywalled Paper")).toBeInTheDocument();
    expect(screen.queryByText("Attention Is All You Need")).not.toBeInTheDocument();
    // Sorting: 2 citing papers before 1.
    const rows = await tableRows();
    expect(rows[0]).toHaveTextContent("Alpha Paywalled Paper");
    expect(rows[0]).toHaveTextContent("2 papers");
    expect(rows[1]).toHaveTextContent("Beta Paywalled Paper");
    expect(rows[1]).toHaveTextContent("1 paper");
    // Title links to the paper page.
    expect(within(rows[0]!).getByRole("link", { name: "Alpha Paywalled Paper" })).toHaveAttribute(
      "href",
      "/papers/paywall-a",
    );
  });

  it("fetches the citing count per paper via citations?direction=in", async () => {
    renderAt("/needs-pdf");
    await screen.findByText("Alpha Paywalled Paper");
    await waitFor(() => {
      const calls = mockApi.GET.mock.calls.filter(([path]) => String(path).endsWith("/citations"));
      const paperIds = calls.map(
        (call) => (call[1] as { params: { path: { paper_id: string } } }).params.path.paper_id,
      );
      expect(paperIds).toContain("paywall-a");
      expect(paperIds).toContain("paywall-b");
      for (const call of calls) {
        const query = (call[1] as { params: { query: Record<string, unknown> } }).params.query;
        expect(query.direction).toBe("in");
      }
    });
  });

  it("shows an empty state when nothing needs a PDF", async () => {
    installFakeBackend({ papers: [SEED] });
    renderAt("/needs-pdf");
    expect(await screen.findByText(/Nothing waiting for a PDF/)).toBeInTheDocument();
  });
});

describe("NeedsPdfPage — PDF upload", () => {
  it("uploads the chosen file as multipart to /papers/{id}/pdf and shows progress then success", async () => {
    let resolveUpload!: (value: unknown) => void;
    const uploadPromise = new Promise((resolve) => {
      resolveUpload = resolve;
    });
    mockApi.POST.mockImplementation((path: string) => {
      if (String(path).endsWith("/pdf")) return uploadPromise;
      return Promise.resolve(ok({}));
    });
    renderAt("/needs-pdf");
    const row = (await tableRows())[0]!;
    const fileInput = within(row).getByLabelText("Choose a PDF file");
    const file = new File(["%PDF-1.4 fake"], "paper.pdf", { type: "application/pdf" });

    await userEvent.upload(fileInput, file);

    // The multipart POST carries the file under the `file` field.
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalled());
    const [path, options] = mockApi.POST.mock.calls[0] as [string, { params: { path: { paper_id: string } }; body: FormData }];
    expect(path).toBe("/api/v1/papers/{paper_id}/pdf");
    expect(options.params.path.paper_id).toBe("paywall-a");
    expect(options.body.get("file")).toBeInstanceOf(File);
    expect((options.body.get("file") as File).name).toBe("paper.pdf");

    // Progress state while the request is in flight.
    expect(await within(row).findByRole("progressbar", { name: "PDF upload progress" })).toBeInTheDocument();
    expect(within(row).getByText(/Uploading paper\.pdf/)).toBeInTheDocument();

    resolveUpload(ok({ artifact: {}, paper: PAYWALL_A }));
    expect(await within(row).findByText(/paper\.pdf uploaded/)).toBeInTheDocument();
  });

  it("shows the API error message when the upload fails", async () => {
    mockApi.POST.mockResolvedValue({
      data: undefined,
      error: { detail: "not a valid PDF" },
      response: new Response(JSON.stringify({ detail: "not a valid PDF" }), { status: 422 }),
    });
    renderAt("/needs-pdf");
    const row = (await tableRows())[0]!;
    const fileInput = within(row).getByLabelText("Choose a PDF file");
    await userEvent.upload(fileInput, new File(["nope"], "broken.pdf", { type: "application/pdf" }));
    expect(await within(row).findByText(/Upload failed for broken\.pdf: not a valid PDF/)).toBeInTheDocument();
    expect(within(row).queryByRole("progressbar")).not.toBeInTheDocument();
  });
});
