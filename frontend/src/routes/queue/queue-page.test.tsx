/**
 * Activity page tests (`/queue`; T11, sprint 5 A10). The generated client (`@/lib/api`) and the
 * auth module (`@/api/auth-api`) are mocked; responses are schema-valid `QueueOverview` /
 * `ExplorationRunView` fixtures, as T8a's stub routes would return them.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { Mock } from "vitest";

import type { components } from "@/api/schema";
import * as authApi from "@/api/auth-api";
import type { User } from "@/api/auth-api";
import { api } from "@/lib/api";
import { createAppRouter } from "@/router";

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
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
    // The shell's sidebar.
    if (path === "/api/v1/papers/counts") {
      const counts = { all: 3, seeds: 1, explored: 2, needs_pdf: 0, labels: {} };
      return Promise.resolve({ data: counts, error: undefined, response: new Response("{}") });
    }
    if (path === "/api/v1/label-pools") {
      return Promise.resolve({ data: { items: [] }, error: undefined, response: new Response("{}") });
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
  window.HTMLElement.prototype.hasPointerCapture = () => false;
  window.HTMLElement.prototype.scrollIntoView = () => {};
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function rowOf(title: string): HTMLElement {
  return screen.getByRole("listitem", { name: title });
}

async function findActivity(): Promise<void> {
  expect(await screen.findByRole("heading", { level: 1, name: "Activity" })).toBeInTheDocument();
}

describe("Activity — rendering", () => {
  it("shows the running item with its step track, elapsed time and origin", async () => {
    renderAt("/queue");
    await findActivity();

    const now = await screen.findByRole("region", { name: "Running now" });
    expect(within(now).getByRole("link", { name: "Running Paper" })).toHaveAttribute("href", "/papers/paper-running");
    expect(within(now).getByTestId("running-step")).toHaveTextContent("Find PDF");
    expect(within(now).getByText(/Elapsed/)).toBeInTheDocument();
    expect(within(now).getByText(/Explored from Seed Paper · depth 2 · priority 40/)).toBeInTheDocument();

    const steps = within(within(now).getByRole("list", { name: "Pipeline steps" })).getAllByRole("listitem");
    expect(steps.map((step) => step.textContent)).toEqual([
      "Resolve, done",
      "Find PDF, in progress",
      "Parse, to do",
      "Analyze, to do",
      "Explore, to do",
    ]);
    expect(steps[1]).toHaveAttribute("aria-current", "step");
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Running · 1 now, 1 up next");
  });

  it("shows four numbers, with the counts by state and depth one click away", async () => {
    renderAt("/queue");
    await findActivity();
    const stats = await screen.findByTestId("queue-stats");
    expect(within(stats).getByText("≈ 3 min")).toBeInTheDocument(); // eta_seconds 187.5
    expect(within(stats).getByText("until the queue is empty")).toBeInTheDocument();
    expect(within(stats).getByText("LLM cost not estimated yet")).toBeInTheDocument();
    expect(within(stats).getByText("running at once")).toBeInTheDocument();

    await userEvent.click(within(stats).getByRole("button", { name: "1 up next: counts by state and depth" }));
    const popover = await screen.findByRole("dialog");
    for (const [name, count] of [
      ["running", "1"],
      ["queued", "1"],
      ["failed", "1"],
      ["depth 1", "1"],
      ["depth 2", "2"],
    ] as const) {
      expect(within(popover).getByText(name).nextElementSibling).toHaveTextContent(count);
    }
  });

  it("lists the next items with kind, state, depth and who enqueued them; failures inline", async () => {
    renderAt("/queue");
    await findActivity();
    const list = await screen.findByRole("list", { name: "Up next" });
    const queued = within(list).getByRole("listitem", { name: "Queued Paper" });
    expect(queued).toHaveTextContent("Process · queued");
    expect(within(queued).getByTestId("queue-item-depth")).toHaveTextContent("depth 1");
    expect(queued).toHaveTextContent(/Seed Paper · .*\d{1,2}:\d{2}/);
    expect(queued).toHaveAccessibleDescription(/#1 in claim order · priority 40 · depth 1 · enqueued by Seed Paper/);

    const failed = within(list).getByRole("listitem", { name: "Failed Paper" });
    expect(failed).toHaveTextContent("HTTP 500 from arXiv · attempt 3");
    expect(within(failed).queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
    // One ellipsized line at the fixed row height; the full error in its tooltip, the row's
    // description and the card the line opens.
    const errorLine = within(failed).getByRole("button", { name: /^Error: HTTP 500 from arXiv · attempt 3/ });
    expect(errorLine).toHaveClass("truncate");
    expect(errorLine).toHaveAttribute("title", "HTTP 500 from arXiv · attempt 3");
    expect(failed).toHaveAccessibleDescription(/error: HTTP 500 from arXiv/);
    await userEvent.click(errorLine);
    const card = await screen.findByRole("dialog");
    expect(card).toHaveTextContent("Last error · attempt 3");
    expect(card).toHaveTextContent("HTTP 500 from arXiv");
  });

  it("shows paused sources as one amber line each", async () => {
    renderAt("/queue");
    await findActivity();
    const sources = await screen.findByRole("list", { name: "Paused sources" });
    expect(within(sources).getByText("Unpaywall")).toBeInTheDocument();
    expect(sources).toHaveTextContent(/Paused source: Unpaywall · retries/);
    expect(sources).toHaveTextContent(/circuit\s+breaker/);
  });

  it("shows each exploration run with its progress, and its counts behind Details", async () => {
    renderAt("/queue");
    await findActivity();
    expect(await screen.findByRole("link", { name: "Seed Paper" })).toHaveAttribute("href", "/papers/paper-seed");
    expect(screen.getByText("10 of 12 references")).toBeInTheDocument();
    expect(screen.getByRole("progressbar", { name: /Seed Paper/ })).toHaveAttribute("aria-valuenow", "83");
    expect(screen.queryByText("8 ready")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(screen.getByRole("button", { name: "Details" })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("8 ready")).toBeInTheDocument();
    expect(screen.getByText("16 discovered")).toBeInTheDocument();
    expect(screen.getByText("4 unexplored (beyond max depth)")).toBeInTheDocument();
    expect(screen.getByText("max depth 2")).toBeInTheDocument();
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
    expect(screen.getByText("the queue is empty")).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: "Up next" })).not.toBeInTheDocument();
    expect(screen.queryByText("Unpaywall")).not.toBeInTheDocument();
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Idle · nothing waiting");
  });

  it("shows the nothing-waiting line when only failed items remain (nothing is bumpable)", async () => {
    mockApi({ ...OVERVIEW, running: null, next_items: [FAILED_ITEM] });
    renderAt("/queue");
    expect(await screen.findByText("Failed Paper")).toBeInTheDocument(); // the list still shows
    expect(
      screen.getByText("Nothing is waiting. Only waiting items can be moved to the front."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });

  it("keeps the list windowed at fixed 52 px rows", async () => {
    const many = Array.from({ length: 50 }, (_, index) => ({
      ...QUEUED_ITEM,
      id: `item-${index}`,
      position: index + 1,
      paper: paper(`paper-${index}`, `Paper ${index}`),
    }));
    mockApi({ ...OVERVIEW, next_items: many });
    renderAt("/queue");
    const list = await screen.findByRole("list", { name: "Up next" });
    expect(list.style.height).toBe(`${50 * 52}px`);
    const rendered = within(list).getAllByRole("listitem");
    expect(rendered.length).toBeLessThan(50);
    expect(rendered[0]).toHaveStyle({ height: "52px" });
  });
});

describe("Activity — global pause/resume controls", () => {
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
    expect(screen.getByTestId("activity-summary")).toHaveTextContent("Paused · 1 up next");
    // The numbers say what happens once resumed, not that work is running now.
    const stats = screen.getByTestId("queue-stats");
    expect(within(stats).getByText("at once, when resumed")).toBeInTheDocument();
    expect(within(stats).queryByText("running at once")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Resume queue" }));
    await waitFor(() => expect(mockPOST).toHaveBeenCalledWith("/api/v1/queue/resume"));
  });
});

describe("Activity — item actions", () => {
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

  it("shows a failed action above the list", async () => {
    mockPATCH.mockResolvedValue({ data: undefined, error: { detail: "item is not waiting" } });
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByText("Queued Paper");
    await user.click(within(rowOf("Queued Paper")).getByRole("button", { name: "Drop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("item is not waiting");
  });

  it("moves between rows with the arrow keys and opens the paper with Enter", async () => {
    const router = renderAt("/queue");
    await screen.findByText("Queued Paper");
    const first = rowOf("Queued Paper");
    first.focus();
    await userEvent.keyboard("{ArrowDown}");
    expect(rowOf("Failed Paper")).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(router.state.location.pathname).toBe("/papers/paper-failed"));
  });
});

describe("Activity — exploration run actions", () => {
  it("pauses an active run", async () => {
    renderAt("/queue");
    const user = userEvent.setup();
    await screen.findByRole("link", { name: "Seed Paper" });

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
    await screen.findByRole("link", { name: "Seed Paper" });
    expect(screen.getByText("paused")).toBeInTheDocument();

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
    await screen.findByRole("link", { name: "Seed Paper" });
    expect(screen.getByText("done")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
  });

  it("says so when there is no exploration run yet", async () => {
    mockApi(OVERVIEW, []);
    renderAt("/queue");
    expect(await screen.findByText(/No exploration runs yet/)).toBeInTheDocument();
  });
});

describe("Activity — live updates", () => {
  it("refetches the queue on queue SSE events and paused sources on source.paused, without polling", async () => {
    vi.stubGlobal("EventSource", MockEventSource);
    renderAt("/queue");
    await screen.findByText("Running Paper");

    const queueGetCalls = () =>
      mockGET.mock.calls.filter(([path]) => path === "/api/v1/queue").length;
    // The overview query (shared with the sidebar's Activity ring) and the paused-sources query
    // both fetch GET /queue.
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
    // One stream for the whole app.
    expect(MockEventSource.instances).toHaveLength(1);
  });

  it("names the analyze sub-step of the running item from the live events", async () => {
    vi.stubGlobal("EventSource", MockEventSource);
    mockApi({ ...OVERVIEW, running: { ...RUNNING_ITEM, current_step: "analyze" } });
    renderAt("/queue");
    const step = await screen.findByTestId("running-step");
    expect(step).toHaveTextContent("Analyze");

    const source = MockEventSource.instances.at(-1);
    if (source === undefined) throw new Error("no EventSource was created");
    act(() => source.emitOpen());
    act(() =>
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "item-running",
        paper_id: "paper-running",
        substep: "summarize",
      }),
    );
    await waitFor(() => expect(step).toHaveTextContent("Analyze · summarize, step 2 of 7"));

    // Another item's sub-step is not this one's.
    act(() =>
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "item-other",
        paper_id: "paper-other",
        substep: "embed",
      }),
    );
    await waitFor(() => expect(step).toHaveTextContent(/^Analyze$/));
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
      expect(screen.getByText("1:05")).toBeInTheDocument();

      act(() => {
        vi.advanceTimersByTime(5000);
      });
      expect(screen.getByText("1:10")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
