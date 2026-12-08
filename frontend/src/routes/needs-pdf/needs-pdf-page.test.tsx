/**
 * Needs-PDF page tests (objective 4): papers in `needs_pdf` are listed sorted by their
 * server-computed `citing_count` (in-library citers, from `GET /api/v1/papers` — no per-row
 * citation queries), and each row has a PDF upload that POSTs multipart to `/papers/{id}/pdf`
 * with progress, success and error states. API mocked via `@/lib/api`.
 *
 * Sprint 5 (U2): the list is the library's reading list (rows are `listitem`s named by their
 * title); the citing count, last searched and added times are on the meta line, and the upload's
 * progress and result replace it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";
import { readPaperListContext } from "@/components/papers/paper-list-context";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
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
// PAYWALL_A is cited by two in-library papers, PAYWALL_B by one (citing_count from the list API).
const PAYWALL_A = { ...makeDetail({
  id: "paywall-a",
  title: "Alpha Paywalled Paper",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
}), citing_count: 2 };
const PAYWALL_B = { ...makeDetail({
  id: "paywall-b",
  title: "Beta Paywalled Paper",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
}), citing_count: 1 };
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

/** Rows of the needs-PDF list, in render order. */
async function tableRows(): Promise<HTMLElement[]> {
  const list = await screen.findByRole("list", { name: "Papers without a PDF" });
  return within(list).getAllByRole("listitem");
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
  });
});

describe("NeedsPdfPage — list and sorting", () => {
  it("requests only needs_pdf papers and sorts them by the citing_count field", async () => {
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
    // Sorting: citing_count 2 before 1.
    const rows = await tableRows();
    expect(rows[0]).toHaveTextContent("Alpha Paywalled Paper");
    expect(rows[0]).toHaveTextContent("cited by 2 in library");
    expect(rows[1]).toHaveTextContent("Beta Paywalled Paper");
    expect(rows[1]).toHaveTextContent("cited by 1 in library");
    // The status is the page itself: no "Needs PDF" tag on its rows.
    expect(rows[0]).not.toHaveTextContent("Needs PDF");
    // Title links to the paper page.
    expect(within(rows[0]!).getByRole("link", { name: "Alpha Paywalled Paper" })).toHaveAttribute(
      "href",
      "/papers/paywall-a",
    );
  });

  it("opening a paper records the list, most-cited first, for J / K and the back link", async () => {
    window.sessionStorage.clear();
    const router = renderAt("/needs-pdf");
    const rows = await tableRows();
    await userEvent.click(within(rows[1]!).getByRole("link", { name: "Beta Paywalled Paper" }));
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/paywall-b"));
    expect(readPaperListContext()).toEqual({
      ids: ["paywall-a", "paywall-b"],
      label: "Needs PDF",
      href: "/needs-pdf",
    });
    expect(await within(screen.getByRole("main")).findByRole("link", { name: "Needs PDF" })).toHaveAttribute(
      "href",
      "/needs-pdf",
    );
  });

  it("does not issue per-row citations?direction=in queries for the count", async () => {
    renderAt("/needs-pdf");
    await screen.findByText("Alpha Paywalled Paper");
    await screen.findByText("Beta Paywalled Paper");
    // The citing count comes from the list response's citing_count field.
    const citationCalls = mockApi.GET.mock.calls.filter(([path]) =>
      String(path).endsWith("/citations"),
    );
    expect(citationCalls).toHaveLength(0);
  });

  it("shows an empty state when nothing needs a PDF", async () => {
    installFakeBackend({ papers: [SEED] });
    renderAt("/needs-pdf");
    expect(await screen.findByText(/Nothing is waiting for a PDF/)).toBeInTheDocument();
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

describe("NeedsPdfPage — PDF re-search (T48)", () => {
  const THREE_DAYS_AGO = new Date(Date.now() - 3 * 24 * 60 * 60 * 1000).toISOString();

  function installResearchBackend() {
    mockApi.POST.mockImplementation((path: string, options?: { body?: Record<string, unknown>; params?: { path?: { paper_id?: string } } }) => {
      if (String(path).endsWith("/pdf-research")) {
        const body = options?.body ?? {};
        if (body.estimate_only === true) {
          return Promise.resolve(ok({ estimate_only: true, papers: 2, enqueued: null }));
        }
        if (body.estimate_only === false) {
          return Promise.resolve(ok({ estimate_only: false, papers: 2, enqueued: 2 }));
        }
        return Promise.resolve(
          ok({ paper_id: options?.params?.path?.paper_id, enqueued: true, skipped: null }),
        );
      }
      return Promise.resolve(ok({}));
    });
  }

  it("shows when the PDF was last searched as a relative time, 'never searched' for null", async () => {
    installFakeBackend({
      papers: [
        SEED,
        { ...PAYWALL_A, pdf_searched_at: THREE_DAYS_AGO } as typeof PAYWALL_A,
        { ...PAYWALL_B, pdf_searched_at: null } as typeof PAYWALL_B,
      ],
    });
    renderAt("/needs-pdf");
    const rows = await tableRows();
    expect(within(rows[0]!).getByText("searched 3 days ago")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("never searched")).toBeInTheDocument();
    // The full timestamp stays available as the tooltip.
    expect(within(rows[0]!).getByText("searched 3 days ago")).toHaveAttribute(
      "title",
      expect.stringContaining("202"),
    );
  });

  it("'Search again' per row posts to /papers/{id}/pdf-research and shows the queued state", async () => {
    installResearchBackend();
    renderAt("/needs-pdf");
    const row = (await tableRows())[0]!;
    const button = within(row).getByRole("button", { name: "Search again" });
    await userEvent.click(button);
    await waitFor(() => {
      const calls = mockApi.POST.mock.calls.filter(([path]) => String(path).endsWith("/pdf-research"));
      expect(calls).toHaveLength(1);
      const [path, options] = calls[0] as [string, { params: { path: { paper_id: string } } }];
      expect(path).toBe("/api/v1/papers/{paper_id}/pdf-research");
      expect(options.params.path.paper_id).toBe("paywall-a");
    });
    expect(await within(row).findByRole("button", { name: "Queued" })).toBeDisabled();
  });

  it("'Search all again' confirms with the count and the paid-analysis warning, then enqueues", async () => {
    installResearchBackend();
    renderAt("/needs-pdf");
    await screen.findByText("Alpha Paywalled Paper");
    await userEvent.click(screen.getByRole("button", { name: "Search all again" }));

    // The dialog fetches the estimate when it opens.
    const dialog = await screen.findByRole("dialog");
    await waitFor(() => {
      const estimateCalls = mockApi.POST.mock.calls.filter(
        ([path, options]) =>
          path === "/api/v1/papers/pdf-research" &&
          (options as { body?: { estimate_only?: boolean } })?.body?.estimate_only === true,
      );
      expect(estimateCalls).toHaveLength(1);
    });
    expect(await within(dialog).findByText(/2 papers would be re-searched/)).toBeInTheDocument();
    expect(
      within(dialog).getByText(/found PDF.*paid LLM analysis|paid LLM analysis/i),
    ).toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole("button", { name: "Search all again" }));
    await waitFor(() => {
      const enqueueCalls = mockApi.POST.mock.calls.filter(
        ([path, options]) =>
          path === "/api/v1/papers/pdf-research" &&
          (options as { body?: { estimate_only?: boolean } })?.body?.estimate_only === false,
      );
      expect(enqueueCalls).toHaveLength(1);
    });
    // The dialog closes after the enqueue succeeds.
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });
});
