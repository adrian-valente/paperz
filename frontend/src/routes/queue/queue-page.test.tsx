/**
 * Queue page tests (T11). The generated client (`@/lib/api`) and the auth module
 * (`@/lib/auth-api`) are mocked; responses are schema-valid `QueueOverview` /
 * `ExplorationRunView` fixtures, as T8a's stub routes would return them.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Mock } from "vitest";

import type { components } from "@/api/schema";
import * as authApi from "@/lib/auth-api";
import type { User } from "@/lib/auth-api";
import { api } from "@/lib/api";
import { createAppRouter } from "@/router";

vi.mock("@/lib/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

vi.mock("@/lib/api", () => ({
  api: { GET: vi.fn(), POST: vi.fn(), PATCH: vi.fn() },
}));

const mockGET = api.GET as unknown as Mock;
const mockPOST = api.POST as unknown as Mock;
const mockPATCH = api.PATCH as unknown as Mock;
const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

type QueueOverview = components["schemas"]["QueueOverview"];
type QueueItemView = components["schemas"]["QueueItemView"];
type PaperListItem = components["schemas"]["PaperListItem"];
type ExplorationRunView = components["schemas"]["ExplorationRunView"];

const MEMBER: User = {
  id: "22222222-2222-2222-2222-222222222222",
  email: "bob@example.org",
  name: "Bob",
  role: "member",
  created_at: "2026-11-26T11:00:00Z",
};

function paper(id: string, title: string, extra: Partial<PaperListItem> = {}): PaperListItem {
  return {
    id,
    title,
    authors: [{ id: `author-${id}`, name: "Ada Lovelace" }],
    citation_key: null,
    created_at: "2026-11-26T09:00:00Z",
    is_seed: false,
    min_depth: 1,
    pdf_status: "unknown",
    status: "queued",
    venue: "arXiv",
    year: 2024,
    ...extra,
  };
}

const RUNNING_ITEM: QueueItemView = {
  id: "item-running",
  paper: paper("paper-running", "Running Paper"),
  kind: "process",
  state: "running",
  priority: 40,
  depth: 2,
  current_step: "pdf_search",
  attempts: 1,
  position: null,
  exploration_run_id: "run-1",
  enqueued_by: null,
  enqueued_at: "2026-11-26T10:00:00Z",
  started_at: "2026-11-26T10:05:00Z",
  finished_at: null,
  last_error: null,
};

const QUEUED_ITEM: QueueItemView = {
  id: "item-queued",
  paper: paper("paper-queued", "Queued Paper"),
  kind: "process",
  state: "queued",
  priority: 40,
  depth: 1,
  attempts: 0,
  position: 1,
  exploration_run_id: "run-1",
  enqueued_by: null,
  enqueued_at: "2026-11-26T10:01:00Z",
};

const FAILED_ITEM: QueueItemView = {
  id: "item-failed",
  paper: paper("paper-failed", "Failed Paper"),
  kind: "process",
  state: "failed",
  priority: 30,
  depth: 2,
  attempts: 3,
  position: null,
  exploration_run_id: "run-1",
  enqueued_by: null,
  enqueued_at: "2026-11-26T10:02:00Z",
  last_error: "HTTP 500 from arXiv",
};

const OVERVIEW: QueueOverview = {
  paused: false,
  paused_reason: null,
  concurrency: 1,
  running: RUNNING_ITEM,
  counts: { by_state: { queued: 1, running: 1, failed: 1 }, by_depth: { "1": 1, "2": 2 } },
  next_items: [QUEUED_ITEM, FAILED_ITEM],
  eta_seconds: 187.5,
  paused_sources: [{ source: "unpaywall", until: "2026-11-26T13:00:00Z" }],
};

const RUN: ExplorationRunView = {
  id: "run-1",
  seed_paper: paper("paper-seed", "Seed Paper", { is_seed: true, min_depth: 0 }),
  max_depth: 2,
  state: "active",
  started_at: "2026-11-26T09:30:00Z",
  // 4 of the 16 discovered papers are beyond the max depth (unexplored): the progress bar
  // uses (ready + needs_pdf + failed) / (discovered - unexplored) = 10 / 12 (C1).
  counts: { discovered: 16, queued: 2, ready: 8, needs_pdf: 1, failed: 1, unexplored: 4 },
};

function mockApi(overview: QueueOverview, runs: ExplorationRunView[] = [RUN]) {
  mockGET.mockImplementation((path: string) => {
    if (path === "/api/v1/queue") return Promise.resolve({ data: overview, error: undefined });
    if (path === "/api/v1/exploration-runs") {
      return Promise.resolve({ data: { items: runs, next_cursor: null }, error: undefined });
    }
    return Promise.reject(new Error(`unexpected GET ${path}`));
  });
  mockPOST.mockResolvedValue({ data: overview, error: undefined });
  mockPATCH.mockResolvedValue({ data: QUEUED_ITEM, error: undefined });
}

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

/** Minimal EventSource stand-in so the root layout's `useEvents()` connects in jsdom. */
class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>();
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  addEventListener(type: string, callback: (ev: MessageEvent) => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(callback);
    this.listeners.set(type, set);
  }

  close(): void {
    this.closed = true;
  }

  emitOpen(): void {
    this.onopen?.(new Event("open"));
  }

  emit(type: string, data: unknown): void {
    const message = { data: JSON.stringify(data) } as MessageEvent;
    for (const callback of this.listeners.get(type) ?? []) callback(message);
  }
}

beforeEach(() => {
  vi.clearAllMocks();
  MockEventSource.instances = [];
  mockFetchMe.mockResolvedValue(MEMBER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  mockApi(OVERVIEW);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function rowOf(title: string): HTMLElement {
  const cell = screen.getByText(title);
  const row = cell.closest("tr");
  if (row === null) throw new Error(`no table row for ${title}`);
  return row;
}

describe("QueuePage — rendering", () => {
  it("shows the running item, counts, ETA, next items, paused sources and runs", async () => {
    renderAt("/queue");

    expect(await screen.findByRole("heading", { name: "Queue" })).toBeInTheDocument();
    // Running item with its current step.
    expect(await screen.findByText("Running Paper")).toBeInTheDocument();
    expect(screen.getByText("step: pdf_search")).toBeInTheDocument();
    expect(screen.getByText(/Elapsed/)).toBeInTheDocument();
    expect(screen.getByText("priority 40")).toBeInTheDocument();

    // Counts by state and depth, ETA.
    expect(screen.getByText("queued: 1")).toBeInTheDocument();
    expect(screen.getByText("running: 1")).toBeInTheDocument();
    expect(screen.getByText("failed: 1")).toBeInTheDocument();
    expect(screen.getByText("depth 1: 1")).toBeInTheDocument();
    expect(screen.getByText("depth 2: 2")).toBeInTheDocument();
    expect(screen.getByText("3m 08s")).toBeInTheDocument(); // eta_seconds 187.5

    // Next items, including the failed one with its error.
    expect(screen.getByText("Queued Paper")).toBeInTheDocument();
    expect(screen.getByText("Failed Paper")).toBeInTheDocument();
    expect(screen.getByText("HTTP 500 from arXiv")).toBeInTheDocument();
    expect(screen.getAllByText("exploration")).toHaveLength(2); // enqueued-by audit trail

    // Paused source (circuit breaker).
    expect(await screen.findByText("unpaywall")).toBeInTheDocument();
    expect(screen.getByText(/circuit\s+breaker/)).toBeInTheDocument();

    // Exploration run with counts and progress.
    expect(await screen.findByText("Seed Paper")).toBeInTheDocument();
    expect(screen.getByText("10 of 12 processed")).toBeInTheDocument();
    expect(screen.getByText("8 ready")).toBeInTheDocument();
    expect(screen.getByText("4 unexplored (beyond max depth)")).toBeInTheDocument();
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "83");
  });

  it("shows an empty running card and empty queue when nothing is pending", async () => {
    mockApi({
      paused: false,
      paused_reason: null,
      concurrency: 1,
      running: null,
      counts: { by_state: {}, by_depth: {} },
      next_items: [],
      eta_seconds: null,
      paused_sources: [],
    });
    renderAt("/queue");
    expect(await screen.findByText(/Nothing is running right now/)).toBeInTheDocument();
    expect(
      screen.getByText("Nothing is waiting. Only waiting items can be moved to the front."),
    ).toBeInTheDocument();
    expect(screen.getByText("unknown")).toBeInTheDocument(); // ETA
    expect(screen.queryByText("unpaywall")).not.toBeInTheDocument();
  });

  it("shows the nothing-waiting line when only failed items remain (nothing is bumpable)", async () => {
    mockApi({ ...OVERVIEW, running: null, next_items: [FAILED_ITEM] });
    renderAt("/queue");
    expect(await screen.findByText("Failed Paper")).toBeInTheDocument(); // the table still shows
    expect(
      screen.getByText("Nothing is waiting. Only waiting items can be moved to the front."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });
});

describe("QueuePage — global pause/resume controls", () => {
  it("pauses with a reason via POST /queue/pause", async () => {
    renderAt("/queue");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Pause queue" }));
    await user.type(await screen.findByLabelText("Reason (optional)"), "rate limit");
    await user.click(screen.getByRole("button", { name: "Confirm pause" }));

    await waitFor(() =>
      expect(mockPOST).toHaveBeenCalledWith("/api/v1/queue/pause", {
        body: { reason: "rate limit" },
      }),
    );
  });

  it("pauses without a reason when the field is left empty", async () => {
    renderAt("/queue");
    const user = userEvent.setup();

    await user.click(await screen.findByRole("button", { name: "Pause queue" }));
    await user.click(await screen.findByRole("button", { name: "Confirm pause" }));

    await waitFor(() =>
      expect(mockPOST).toHaveBeenCalledWith("/api/v1/queue/pause", { body: { reason: null } }),
    );
  });

  it("shows the paused state prominently and resumes via POST /queue/resume", async () => {
    mockApi({ ...OVERVIEW, paused: true, paused_reason: "maintenance" });
    renderAt("/queue");
    const user = userEvent.setup();

    expect(await screen.findByText("Queue paused")).toBeInTheDocument();
    expect(screen.getByText(/Reason: maintenance/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Resume queue" }));
    await waitFor(() => expect(mockPOST).toHaveBeenCalledWith("/api/v1/queue/resume"));
  });
});

describe("QueuePage — item actions", () => {
  it('moves a queued item to the front via "Run next" (PATCH {priority})', async () => {
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Queued Paper");

    const runNext = within(rowOf("Queued Paper")).getByRole("button", { name: "Run next" });
    expect(runNext).toHaveAttribute("title", "Move to the front of the queue");
    await user.click(runNext);

    await waitFor(() =>
      expect(mockPATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-queued" } },
        // max(100, visible priorities 40/40/30) + 1
        body: { priority: 101 },
      }),
    );
  });

  it("drops a queued item via PATCH {state: cancelled}", async () => {
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Queued Paper");

    await user.click(within(rowOf("Queued Paper")).getByRole("button", { name: "Drop" }));

    await waitFor(() =>
      expect(mockPATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-queued" } },
        body: { state: "cancelled" },
      }),
    );
  });

  it("retries a failed item with an empty PATCH body (re-enqueue at original priority)", async () => {
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Failed Paper");

    await user.click(within(rowOf("Failed Paper")).getByRole("button", { name: "Retry" }));

    await waitFor(() =>
      expect(mockPATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-failed" } },
        body: {},
      }),
    );
  });
});

describe("QueuePage — exploration run actions", () => {
  it("pauses an active run", async () => {
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Seed Paper");

    await user.click(screen.getByRole("button", { name: "Pause" }));

    await waitFor(() =>
      expect(mockPOST).toHaveBeenCalledWith("/api/v1/exploration-runs/{run_id}/pause", {
        params: { path: { run_id: "run-1" } },
      }),
    );
  });

  it("resumes a paused run and cancels it", async () => {
    mockApi(OVERVIEW, [{ ...RUN, state: "paused" }]);
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Seed Paper");

    await user.click(screen.getByRole("button", { name: "Resume" }));
    await waitFor(() =>
      expect(mockPOST).toHaveBeenCalledWith("/api/v1/exploration-runs/{run_id}/resume", {
        params: { path: { run_id: "run-1" } },
      }),
    );

    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(mockPOST).toHaveBeenCalledWith("/api/v1/exploration-runs/{run_id}/cancel", {
        params: { path: { run_id: "run-1" } },
      }),
    );
  });

  it("offers no actions for a finished run", async () => {
    mockApi(OVERVIEW, [{ ...RUN, state: "done" }]);
    renderAt("/queue");
    await screen.findByText("Seed Paper");
    expect(screen.getByText("done")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
  });
});

describe("QueuePage — live updates", () => {
  it("refetches the queue on queue SSE events and paused sources on source.paused, without polling", async () => {
    vi.stubGlobal("EventSource", MockEventSource);
    renderAt("/queue");
    await screen.findByText("Running Paper");

    const queueGetCalls = () =>
      mockGET.mock.calls.filter(([path]) => path === "/api/v1/queue").length;
    // The overview query and the paused-sources query both fetch GET /queue.
    await waitFor(() => expect(queueGetCalls()).toBe(2));

    const source = MockEventSource.instances.at(-1);
    if (source === undefined) throw new Error("no EventSource was created");
    act(() => source.emitOpen());
    act(() =>
      source.emit("queue.item", {
        type: "queue.item",
        item_id: "item-queued",
        paper_id: "paper-queued",
        state: "running",
        priority: 40,
        error: null,
      }),
    );
    await waitFor(() => expect(queueGetCalls()).toBe(3));

    act(() => source.emit("source.paused", { type: "source.paused", source: "s2", until: null }));
    await waitFor(() => expect(queueGetCalls()).toBe(4));

    // No polling: nothing refetches on its own afterwards.
    expect(mockGET.mock.calls.filter(([path]) => path === "/api/v1/queue")).toHaveLength(4);
  });

  it("ticks the running item's elapsed time client-side from started_at", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-26T12:00:00Z"));
    try {
      mockApi({
        ...OVERVIEW,
        running: { ...RUNNING_ITEM, started_at: "2026-11-26T11:58:55Z" },
      });
      renderAt("/queue");
      // Flush the query promises; the fake clock tick also runs TanStack Query's queued
      // microtask notifications (queueMicrotask is faked along with the timers).
      for (let i = 0; i < 10; i++) {
        await act(async () => {
          await Promise.resolve();
        });
        act(() => {
          vi.advanceTimersByTime(1);
        });
      }
      expect(screen.getByText("1m 05s")).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(5000);
      });
      expect(screen.getByText("1m 10s")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
