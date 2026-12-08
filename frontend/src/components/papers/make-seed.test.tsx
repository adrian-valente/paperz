/**
 * "Make seed" (follow-up F1) on the paper page: the action-row button only on a paper that is not
 * a seed; its confirm states the server's count of unprocessed references; confirming posts
 * `POST /papers/{id}/seed`, then the Seed mark appears, the button goes, a toast links to
 * Activity, and the library's lists and counts are refreshed. Cancel sends nothing; a failure
 * stays in the dialog. API mocked via `@/lib/api`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { makeSeedConsequence } from "@/components/papers/make-seed-copy";
import {
  fail,
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
  ok,
  TEST_USER,
} from "@/components/papers/test-mocks";
import { resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { createAppRouter } from "@/router";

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

const EXPLORED = makeDetail({
  id: "ref-1",
  title: "Deep Residual Learning",
  status: "ready",
  pdf_status: "found",
  is_seed: false,
  min_depth: 1,
  reference_counts: REFERENCE_COUNTS,
});
const SEEDED = { ...EXPLORED, is_seed: true, min_depth: 0 };
const SEED = makeDetail({ id: "seed-1", title: "Attention Is All You Need", is_seed: true, min_depth: 0 });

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
  installFakeBackend({ papers: [EXPLORED, SEED] });
});

describe("makeSeedConsequence", () => {
  it("says how many references will be processed", () => {
    expect(makeSeedConsequence(12)).toBe(
      "Its 12 unprocessed references will be processed at depth 1, like a paper you add; outputs already up to date are not recomputed.",
    );
    expect(makeSeedConsequence(1)).toContain("Its 1 unprocessed reference will be processed at depth 1");
    expect(makeSeedConsequence(0)).toContain("Its references are already processed");
  });
});

describe("Make seed", () => {
  it("is not offered on a seed", async () => {
    renderAt("/papers/seed-1");
    const actions = await screen.findByTestId("paper-actions");
    expect(within(actions).getByRole("button", { name: "Note" })).toBeInTheDocument();
    expect(within(actions).queryByRole("button", { name: "Make seed" })).not.toBeInTheDocument();
  });

  it("confirms with the server's count, then the paper is a seed and a toast links to Activity", async () => {
    const user = userEvent.setup();
    mockApi.POST.mockImplementation((path: string) => {
      if (path !== "/api/v1/papers/{paper_id}/seed") return Promise.resolve(fail(404, "unexpected"));
      // The server now answers the paper as a seed (refetches after the invalidation agree).
      installFakeBackend({ papers: [SEEDED, SEED] });
      return Promise.resolve(ok({ paper: SEEDED, references_queued: 12 }));
    });
    renderAt("/papers/ref-1");
    const actions = await screen.findByTestId("paper-actions");
    expect(screen.queryByTitle("A seed: added to the library by hand")).not.toBeInTheDocument();
    // Read, Graph, Note, Make seed, More — in that order.
    const names = Array.from(actions.querySelectorAll("a, button"), (element) =>
      element.getAttribute("aria-label") ?? element.textContent?.trim(),
    );
    expect(names.indexOf("Make seed")).toBe(names.indexOf("Note") + 1);
    expect(names.indexOf("More actions")).toBe(names.indexOf("Make seed") + 1);
    const before = countsRequests();

    await user.click(within(actions).getByRole("button", { name: "Make seed" }));
    const dialog = await screen.findByRole("dialog", { name: "Make this paper a seed?" });
    expect(dialog).toHaveAccessibleDescription(
      "Its 12 unprocessed references will be processed at depth 1, like a paper you add; outputs already up to date are not recomputed.",
    );
    await user.click(within(dialog).getByRole("button", { name: "Make seed" }));

    expect(mockApi.POST).toHaveBeenCalledWith("/api/v1/papers/{paper_id}/seed", {
      params: { path: { paper_id: "ref-1" } },
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(await screen.findByTitle("A seed: added to the library by hand")).toHaveTextContent("Seed");
    expect(within(actions).queryByRole("button", { name: "Make seed" })).not.toBeInTheDocument();
    const toast = screen.getAllByRole("status").find((element) => element.textContent?.startsWith("Now a seed"));
    if (toast === undefined) throw new Error("no toast");
    expect(toast).toHaveTextContent("Now a seed · 12 references queued · Follow on Activity");
    expect(within(toast).getByRole("link", { name: "Follow on Activity" })).toHaveAttribute("href", "/queue");
    // The library's lists and the sidebar's counts refresh.
    await waitFor(() => expect(countsRequests()).toBeGreaterThan(before));
  });

  it("Cancel sends nothing; a failure stays in the dialog", async () => {
    const user = userEvent.setup();
    mockApi.POST.mockResolvedValue(fail(500, "database unavailable"));
    renderAt("/papers/ref-1");
    const actions = await screen.findByTestId("paper-actions");

    await user.click(within(actions).getByRole("button", { name: "Make seed" }));
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(mockApi.POST).not.toHaveBeenCalled();

    await user.click(within(actions).getByRole("button", { name: "Make seed" }));
    const dialog = await screen.findByRole("dialog");
    await user.click(within(dialog).getByRole("button", { name: "Make seed" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("database unavailable");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(within(actions).getByRole("button", { name: "Make seed" })).toBeInTheDocument();
  });
});
