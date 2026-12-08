/**
 * Adversarial review of F1 item 3 (the "Run next" bump UX) — focus: the priority sent when the
 * queue overview has not loaded yet (the paper page renders before `GET /queue` resolves).
 *
 * `bumpPriority(overview)` must degrade to a safe fallback when `overview` is undefined/null,
 * and the "Run next" button on the paper page must still fire the PATCH in that state. (The
 * server recomputes the priority over all open items in `service.bump`, so any value works —
 * pinned here so a future API change that honours the client value cannot silently break
 * "run next" on the paper page.)
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { bumpPriority } from "@/components/queue/api";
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

const QUEUED = makeDetail({
  id: "queued-1",
  title: "A Queued Stub",
  status: "queued",
  pdf_status: "unknown",
  is_seed: false,
  min_depth: 1,
  queue: {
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
  },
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

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [QUEUED] });
});

describe("bumpPriority — overview not loaded", () => {
  it("falls back above the 100 seed priority when the overview is undefined or null", () => {
    expect(bumpPriority(undefined)).toBeGreaterThan(100);
    expect(bumpPriority(null)).toBeGreaterThan(100);
    expect(bumpPriority(undefined)).toBe(101);
  });

  it("uses the visible priorities when the overview is loaded", () => {
    expect(
      bumpPriority({
        paused: false,
        paused_reason: null,
        concurrency: 1,
        running: { priority: 200 } as never,
        counts: { by_state: {}, by_depth: {} },
        next_items: [{ priority: 40 } as never, { priority: 30 } as never],
        eta_seconds: null,
        paused_sources: [],
      }),
    ).toBe(201);
  });
});

describe("PaperPage — Run next while GET /queue is still loading", () => {
  it("still fires the PATCH with the fallback priority (server recomputes the real one)", async () => {
    // The queue overview never resolves: overview.data stays undefined while the paper loads.
    const realGet = mockApi.GET.getMockImplementation();
    mockApi.GET.mockImplementation((path: string, options?: unknown) => {
      if (path === "/api/v1/queue") return new Promise(() => {}); // pending forever
      return realGet?.(path, options as never) ?? Promise.reject(new Error("unexpected GET " + path));
    });
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));

    renderAt("/papers/queued-1");
    await screen.findByRole("heading", { name: /A Queued Stub/ });
    // Sprint 5: "Run next" sits in the status line under the action row.
    const statusLine = screen.getByTestId("paper-status-line");
    const runNext = within(statusLine).getByRole("button", { name: "Run next" });
    expect(runNext).toBeEnabled();
    const user = userEvent.setup();
    await user.click(runNext);
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: { priority: 101 }, // bumpPriority(undefined): safe fallback, clears the 100 seed priority
      }),
    );
  });
});
