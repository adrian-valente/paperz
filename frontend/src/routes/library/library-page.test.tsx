/**
 * Library page tests (objective 8 + the add-paper dialog, R4): the table renders rows and links,
 * every filter maps to the right `GET /api/v1/papers` query parameter, the debounced free-form
 * search, cursor pagination ("Load more"), and adding a paper shows "added" vs. "already in
 * library" with a link. The removed controls (Status select, "Needs PDF only", "Show unexplored
 * references", Pool select) are gone. The API client is mocked (`@/lib/api`), the session comes
 * from a mocked `@/api/auth-api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  makeListItem,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";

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
  authors: [{ id: "a1", name: "Ashish Vaswani" }],
  year: 2017,
  venue: "NeurIPS",
  status: "ready",
  pdf_status: "found",
  is_seed: true,
  min_depth: 0,
});
const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  authors: [{ id: "a2", name: "Kaiming He" }],
  year: 2016,
  venue: "CVPR",
  status: "needs_pdf",
  pdf_status: "not_found",
  is_seed: false,
  min_depth: 1,
});
const QUEUED_STUB = makeDetail({
  id: "stub-1",
  title: "Graph Representation Learning with Transformers",
  status: "queued",
  pdf_status: "unknown",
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

/** Last `GET /api/v1/papers` call's query parameters. */
function lastListQuery(): Record<string, unknown> {
  const calls = mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers");
  const last = calls[calls.length - 1];
  return (last?.[1] as { params: { query: Record<string, unknown> } }).params.query;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [SEED, REFERENCE, QUEUED_STUB] });
});

describe("LibraryPage — table", () => {
  it("renders one row per paper with title link, author, year, venue, badges and origin", async () => {
    renderAt("/library");
    expect(await screen.findByText("Attention Is All You Need")).toBeInTheDocument();
    expect(screen.getByText("Deep Residual Learning")).toBeInTheDocument();
    expect(screen.getByText("Graph Representation Learning with Transformers")).toBeInTheDocument();
    expect(screen.getByText("Ashish Vaswani")).toBeInTheDocument();
    expect(screen.getByText("2017")).toBeInTheDocument();
    expect(screen.getByText("NeurIPS")).toBeInTheDocument();
    // Status + PDF badges, seed/depth origin (scoped to the table; the sidebar also has a
    // "Needs PDF" nav link).
    const table = screen.getByRole("table");
    expect(within(table).getByText("Ready")).toBeInTheDocument();
    expect(within(table).getByText("Needs PDF")).toBeInTheDocument();
    expect(within(table).getByText("PDF found")).toBeInTheDocument();
    expect(within(table).getByText("No PDF")).toBeInTheDocument();
    expect(within(table).getByText("seed")).toBeInTheDocument();
    expect(within(table).getAllByText(/depth 1/).length).toBe(2);
    // Titles link to the paper pages.
    const titleLink = screen.getByRole("link", { name: "Attention Is All You Need" });
    expect(titleLink).toHaveAttribute("href", "/papers/seed-1");
  });

  it("shows an empty state when no paper matches", async () => {
    installFakeBackend({ papers: [] });
    renderAt("/library");
    expect(await screen.findByText(/No papers match these filters/)).toBeInTheDocument();
  });

  it("paginates with the opaque cursor via Load more", async () => {
    const many = Array.from({ length: 60 }, (_, index) =>
      makeListItem({ id: `p-${index}`, title: `Paper ${index}` }),
    );
    const details = many.map((item) => makeDetail({ ...item }));
    installFakeBackend({ papers: details });
    renderAt("/library");
    await screen.findByText("Paper 0");
    expect(mockApi.GET).toHaveBeenCalledWith(
      "/api/v1/papers",
      expect.objectContaining({
        params: expect.objectContaining({ query: expect.objectContaining({ limit: 50 }) }),
      }),
    );
    const loadMore = screen.getByRole("button", { name: "Load more" });
    await userEvent.click(loadMore);
    await waitFor(() => expect(lastListQuery().cursor).toBe("50"));
    expect(await screen.findByText("Paper 59")).toBeInTheDocument();
  });
});

describe("LibraryPage — filters", () => {
  it("the removed controls are gone (no Status select, Needs-PDF / unexplored checkboxes, Pool select)", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    expect(screen.queryByRole("combobox", { name: /status/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: "Pool" })).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Needs PDF only")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Show unexplored references")).not.toBeInTheDocument();
    // …and no scope/status parameter is ever sent.
    expect(lastListQuery().status).toBeUndefined();
    expect(lastListQuery().show_unexplored).toBeUndefined();
    expect(lastListQuery().pool_id).toBeUndefined();
  });

  it("filters seeds vs. explored references", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    await userEvent.click(screen.getByRole("combobox", { name: /origin/i }));
    await userEvent.click(screen.getByRole("option", { name: "Seeds (added by you)" }));
    await waitFor(() => expect(lastListQuery().is_seed).toBe(true));
    await waitFor(() =>
      expect(screen.queryByText("Deep Residual Learning")).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("Attention Is All You Need")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("combobox", { name: /origin/i }));
    await userEvent.click(screen.getByRole("option", { name: "Explored references" }));
    await waitFor(() => expect(lastListQuery().is_seed).toBe(false));
  });

  it("filters by year range", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    await userEvent.type(screen.getByLabelText("Year from"), "2017");
    await waitFor(() => expect(lastListQuery().year_from).toBe(2017));
    await userEvent.type(screen.getByLabelText("Year to"), "2017");
    await waitFor(() => expect(lastListQuery().year_to).toBe(2017));
    await waitFor(() =>
      expect(screen.queryByText("Deep Residual Learning")).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("Attention Is All You Need")).toBeInTheDocument();
  });

  it("debounces the free-form search into q", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    const search = screen.getByPlaceholderText("Title, author, year, label…");
    await userEvent.type(search, "attention");
    await waitFor(() => expect(lastListQuery().q).toBe("attention"), { timeout: 3000 });
    await waitFor(() =>
      expect(screen.queryByText("Deep Residual Learning")).not.toBeInTheDocument(),
    );
    expect(await screen.findByText("Attention Is All You Need")).toBeInTheDocument();
  });

  it("keeps the search in the URL", async () => {
    const router = renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    await userEvent.type(screen.getByPlaceholderText("Title, author, year, label…"), "vaswani");
    await waitFor(() => expect(lastListQuery().q).toBe("vaswani"), { timeout: 3000 });
    await waitFor(() =>
      expect(router.state.location.search).toMatchObject({ q: "vaswani" }),
    );
    // And the URL initializes the box on load.
    cleanup();
    renderAt("/library?q=attention");
    expect(await screen.findByPlaceholderText("Title, author, year, label…")).toHaveValue("attention");
  });

  it("reset clears all filters", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    await userEvent.type(screen.getByLabelText("Year from"), "2017");
    await waitFor(() => expect(lastListQuery().year_from).toBe(2017));
    await userEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    await waitFor(() => expect(lastListQuery().year_from).toBeUndefined());
    expect(screen.getByLabelText("Year from")).toHaveValue(null);
  });
});

describe("LibraryPage — add paper dialog", () => {
  it("shows 'Added to your library' with a link for a new paper", async () => {
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers") return Promise.resolve(ok({ created: true, paper: SEED }));
      return Promise.resolve(ok({}));
    });
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "10.48550/arXiv.1706.03762");
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers", {
        body: { identifier: "10.48550/arXiv.1706.03762" },
      }),
    );
    expect(await screen.findByText("Added to your library")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Open Attention Is All You Need/ });
    expect(link).toHaveAttribute("href", "/papers/seed-1");
  });

  it("shows 'Already in your library' when the paper exists", async () => {
    mockApi.POST.mockImplementation((path: string) => {
      if (path === "/api/v1/papers") return Promise.resolve(ok({ created: false, paper: REFERENCE }));
      return Promise.resolve(ok({}));
    });
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "10.1109/cvpr.2016.90");
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    expect(await screen.findByText("Already in your library")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open Deep Residual Learning/ })).toHaveAttribute(
      "href",
      "/papers/ref-1",
    );
  });

  it("shows the API error when adding fails", async () => {
    mockApi.POST.mockResolvedValue({
      data: undefined,
      error: { detail: "could not resolve identifier" },
      response: new Response(JSON.stringify({ detail: "could not resolve identifier" }), {
        status: 422,
      }),
    });
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    await user.type(await screen.findByLabelText("Identifier or URL"), "not-an-id");
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    expect(await screen.findByText(/could not resolve identifier/)).toBeInTheDocument();
  });

  it("keeps the submit button disabled while the identifier is empty", async () => {
    renderAt("/library");
    await screen.findByText("Attention Is All You Need");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    const dialog = await screen.findByRole("dialog");
    const submit = within(dialog).getByRole("button", { name: "Add paper" });
    expect(submit).toBeDisabled();
  });
});
