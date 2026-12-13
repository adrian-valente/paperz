/**
 * "Add to library" on the reference page: the primary button posts
 * `POST /api/v1/papers/{paper_id}/library` once (a double click never double-submits), the
 * response's detail goes into the query cache so the page switches to the library paper page
 * in place (the status line shows processing, SSE refetches keep working), a toast links to
 * Activity, and the library's lists and the sidebar's counts refresh. A failure shows inline
 * and the button works again. API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { createAppRouter } from "@/router";
import {
  fail,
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

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const REFERENCE_COUNTS = { total: 20, linked: 18, in_library: 6, unresolved: 2, unprocessed: 12, by_type: {} };

const REFERENCE = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  status: "unprocessed",
  pdf_status: "unknown",
  in_library: false,
  reference_counts: REFERENCE_COUNTS,
  cited_by_count: 1,
});
/** The same paper once the server answered: in the library, with its process item queued. */
const ADDED = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  status: "queued",
  pdf_status: "unknown",
  in_library: true,
  reference_counts: REFERENCE_COUNTS,
  cited_by_count: 1,
  queue: {
    item_id: "item-1",
    kind: "process",
    state: "queued",
    current_step: null,
    priority: 100,
    position: 1,
    attempts: 0,
    last_error: null,
    enqueued_at: "2026-12-12T10:00:00Z",
    started_at: null,
  },
});
const LIBRARY_PAPER = makeDetail({ id: "lib-1", title: "Attention Is All You Need", in_library: true });

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router };
}

function countsRequests(): number {
  return mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers/counts").length;
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  resetDisclosureMemoryCache();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [REFERENCE, LIBRARY_PAPER], citations: [["lib-1", "ref-1", { kind: "stub", sources: ["s2"] }]] });
});

describe("Add to library on the reference page", () => {
  it("is not offered on a paper already in the library", async () => {
    renderAt("/papers/lib-1");
    await screen.findByTestId("paper-stack");
    expect(screen.queryByRole("button", { name: "Add to library" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("reference-actions")).not.toBeInTheDocument();
  });

  it("posts once on a double click, then switches to the library paper page in place", async () => {
    const user = userEvent.setup();
    let resolvePost: ((value: unknown) => void) | null = null;
    mockApi.POST.mockImplementation((path: string) => {
      if (path !== "/api/v1/papers/{paper_id}/library") return Promise.resolve(fail(404, "unexpected"));
      // The server now answers the paper as in the library (refetches after the invalidation agree).
      installFakeBackend({
        papers: [ADDED, LIBRARY_PAPER],
        citations: [["lib-1", "ref-1", { kind: "stub", sources: ["s2"] }]],
      });
      return new Promise((resolve) => {
        resolvePost = resolve;
      });
    });
    renderAt("/papers/ref-1");
    const actions = await screen.findByTestId("reference-actions");
    const add = within(actions).getByRole("button", { name: "Add to library" });
    const before = countsRequests();

    // Pressing it twice while the request is in flight submits once.
    await user.click(add);
    await user.click(add);
    expect(mockApi.POST).toHaveBeenCalledTimes(1);
    expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/library", {
      params: { path: { paper_id: "ref-1" } },
    });
    expect(add).toBeDisabled();

    resolvePost!(ok({ paper: ADDED }));

    // The page becomes the library paper page in place: the stack appears, the status line
    // shows the queued processing, the reference-only sections stay away.
    await screen.findByTestId("paper-stack");
    expect(screen.queryByTestId("reference-actions")).not.toBeInTheDocument();
    const line = screen.getByTestId("paper-status-line");
    expect(line).toHaveTextContent("Queued");
    expect(line).toHaveTextContent("position 1");
    // A short toast links to Activity.
    const toast = screen.getAllByRole("status").find((element) => element.textContent?.startsWith("Now in your library"));
    if (toast === undefined) throw new Error("no toast");
    expect(toast).toHaveTextContent("Now in your library · Follow on Activity");
    expect(within(toast).getByRole("link", { name: "Follow on Activity" })).toHaveAttribute("href", "/queue");
    // The library's lists and the sidebar's counts refresh.
    await waitFor(() => expect(countsRequests()).toBeGreaterThan(before));
  });

  it("shows the error inline and lets the user try again", async () => {
    const user = userEvent.setup();
    mockApi.POST.mockResolvedValue(fail(500, "database unavailable"));
    renderAt("/papers/ref-1");
    const actions = await screen.findByTestId("reference-actions");
    const add = within(actions).getByRole("button", { name: "Add to library" });

    await user.click(add);
    expect(await within(actions).findByRole("alert")).toHaveTextContent("database unavailable");
    // Still the reference page, the button enabled again.
    expect(screen.getByTestId("reference-actions")).toBeInTheDocument();
    expect(add).toBeEnabled();
    expect(mockApi.POST).toHaveBeenCalledTimes(1);

    // A retry can succeed.
    mockApi.POST.mockResolvedValue(ok({ paper: ADDED }));
    installFakeBackend({
      papers: [ADDED, LIBRARY_PAPER],
      citations: [["lib-1", "ref-1", { kind: "stub", sources: ["s2"] }]],
    });
    await user.click(add);
    await screen.findByTestId("paper-stack");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});
