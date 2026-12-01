/**
 * Library type column / type filter / stale indicator tests (planning T23; sprint 3 / T36 moves
 * the type filter server-side): the table has a Type column (badge from the shared palette +
 * the "analysis stale" indicator when the cached paper detail is stale) and a Labels column;
 * the Type filter in the filter bar sends the `type` query parameter to `GET /api/v1/papers`
 * (T30 contract) — only "Not classified" is filtered client-side.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import { queryKeys } from "@/lib/query-keys";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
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

const METHOD = makeDetail({
  id: "method-1",
  title: "Attention Is All You Need",
  status: "ready",
  primary_type: { key: "method", name: "Method / tool / algorithm" },
});
const REVIEW = makeDetail({
  id: "review-1",
  title: "A Survey of Graph Neural Networks",
  status: "ready",
  primary_type: { key: "review", name: "Review / survey" },
});
const UNCLASSIFIED = makeDetail({
  id: "plain-1",
  title: "Some Unprocessed Stub",
  status: "queued",
  primary_type: null,
});

function renderLibrary(queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: ["/library"] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, queryClient };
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
  installFakeBackend({ papers: [METHOD, REVIEW, UNCLASSIFIED] });
});

describe("LibraryPage — type column", () => {
  it("renders a Type column with the type badge per row and — for unclassified papers", async () => {
    renderLibrary();
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    expect(screen.getByRole("columnheader", { name: "Type" })).toBeInTheDocument();
    const methodRow = screen.getByRole("row", { name: /Attention Is All You Need/ });
    const badge = within(methodRow).getByTitle("Paper type: method");
    expect(badge).toHaveTextContent("Method / tool / algorithm");
    const reviewRow = screen.getByRole("row", { name: /A Survey of Graph Neural Networks/ });
    expect(within(reviewRow).getByTitle("Paper type: review")).toHaveTextContent("Review / survey");
    const plainRow = screen.getByRole("row", { name: /Some Unprocessed Stub/ });
    // No type badge and no label chips: both columns render the em-dash placeholder.
    expect(within(plainRow).getAllByText("—").length).toBe(2);
    expect(within(plainRow).queryByTitle(/Paper type:/)).not.toBeInTheDocument();
  });

  it("shows the stale indicator on rows whose cached detail is stale", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const staleDetail = makeDetail({
      id: "method-1",
      analysis_status: "stale",
      primary_type: { key: "method", name: "Method / tool / algorithm" },
    });
    queryClient.setQueryData(queryKeys.papers.detail("method-1"), staleDetail);
    renderLibrary(queryClient);
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    const methodRow = screen.getByRole("row", { name: /Attention Is All You Need/ });
    expect(within(methodRow).getByText("stale")).toBeInTheDocument();
    const reviewRow = screen.getByRole("row", { name: /A Survey of Graph Neural Networks/ });
    expect(within(reviewRow).queryByText("stale")).not.toBeInTheDocument();
  });
});

describe("LibraryPage — type filter", () => {
  it("sends the type server-side (type=review) and the API filters the rows", async () => {
    renderLibrary();
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    await userEvent.click(screen.getByRole("combobox", { name: "Type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Review / survey" }));
    await waitFor(() => expect(lastListQuery().type).toBe("review"));
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "Attention Is All You Need" })).not.toBeInTheDocument(),
    );
    expect(screen.getByRole("link", { name: "A Survey of Graph Neural Networks" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Some Unprocessed Stub" })).not.toBeInTheDocument();
  });

  it('"Not classified" shows only papers without a type', async () => {
    renderLibrary();
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    await userEvent.click(screen.getByRole("combobox", { name: "Type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Not classified" }));
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "Some Unprocessed Stub" })).toBeInTheDocument(),
    );
    expect(screen.queryByRole("link", { name: "Attention Is All You Need" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "A Survey of Graph Neural Networks" })).not.toBeInTheDocument();
  });

  it('"All types" shows every row again', async () => {
    renderLibrary();
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    await userEvent.click(screen.getByRole("combobox", { name: "Type" }));
    await userEvent.click(await screen.findByRole("option", { name: "Review / survey" }));
    await waitFor(() =>
      expect(screen.queryByRole("link", { name: "Attention Is All You Need" })).not.toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("combobox", { name: "Type" }));
    await userEvent.click(await screen.findByRole("option", { name: "All types" }));
    await waitFor(() =>
      expect(screen.getByRole("link", { name: "Attention Is All You Need" })).toBeInTheDocument(),
    );
    expect(screen.getByRole("link", { name: "A Survey of Graph Neural Networks" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Some Unprocessed Stub" })).toBeInTheDocument();
  });

  it("offers the six default types in the filter", async () => {
    renderLibrary();
    await screen.findByRole("link", { name: "Attention Is All You Need" });
    await userEvent.click(screen.getByRole("combobox", { name: "Type" }));
    for (const name of [
      "Observation / new data",
      "Method / tool / algorithm",
      "Theory / framework",
      "Proof / formal result",
      "Review / survey",
      "Opinion / perspective",
    ]) {
      expect(await screen.findByRole("option", { name })).toBeInTheDocument();
    }
  });
});
