/**
 * Queue status strip tests (PP polish round; design §6.7, §9.4): the strip at the top of the
 * paper page shows "Queued — position N in the queue" (with Run next), "Processing — step X"
 * with the current analyze sub-step, "Waiting for a PDF" when parked and "Failed: <error>"
 * (with Retry) for the most recent failed item, and updates live from SSE `queue.item`,
 * `queue.step`, `analysis.substep` and `paper.status` events without a reload — the strip
 * invalidates the paper detail query on queue events, so the refetched `queue` drives it.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { QueueStatusStrip } from "@/components/papers/queue-status";
import {
  EMPTY_QUEUE_OVERVIEW,
  installDomStubs,
  makeDetail,
  mockApi,
  ok,
} from "@/components/papers/test-mocks";
import { usePaper, type PaperQueueStatus } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

/** Minimal EventSource stand-in (same approach as `use-events.test.tsx`). */
class MockEventSource {
  static instances: MockEventSource[] = [];
  readonly url: string;
  onopen: ((ev: Event) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>();
  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }
  addEventListener(type: string, callback: (ev: MessageEvent) => void): void {
    const set = this.listeners.get(type) ?? new Set();
    set.add(callback);
    this.listeners.set(type, set);
  }
  removeEventListener(): void {}
  close(): void {}
  emit(type: string, data: unknown): void {
    const message = { data: JSON.stringify(data) } as MessageEvent;
    for (const callback of this.listeners.get(type) ?? []) callback(message);
  }
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  MockEventSource.instances = [];
  vi.stubGlobal("EventSource", MockEventSource);
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function makeQueue(overrides: Partial<PaperQueueStatus> = {}): PaperQueueStatus {
  return {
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
    ...overrides,
  };
}

function renderWithClient(ui: React.ReactElement, queryClient = new QueryClient()) {
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

/** Renders the strip the way the paper page does: from the live paper-detail query, so SSE
 * invalidations show up in the prop. The fake GET reads `detail.current`, so the test can
 * "commit" a new queue state before emitting the event. */
function Harness({ paperId }: { paperId: string }) {
  const query = usePaper(paperId);
  if (query.data == null) return null;
  return <QueueStatusStrip paperId={paperId} queue={query.data.queue ?? null} />;
}

function installDetailBackend(detail: { current: ReturnType<typeof makeDetail> }) {
  mockApi.GET.mockImplementation((path: string, options?: unknown) => {
    if (path === "/api/v1/queue") return Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW));
    if (path === "/api/v1/papers/{paper_id}") {
      const paperId = (options as { params?: { path?: { paper_id?: string } } })?.params?.path
        ?.paper_id;
      return paperId === detail.current.id
        ? Promise.resolve(ok(detail.current))
        : Promise.resolve(ok(null));
    }
    return Promise.reject(new Error("unexpected GET " + path));
  });
}

describe("QueueStatusStrip — states", () => {
  it("renders nothing when the paper has no open or failed queue item", () => {
    renderWithClient(<QueueStatusStrip paperId="p1" queue={null} />);
    expect(screen.queryByTestId("queue-status-strip")).not.toBeInTheDocument();
  });

  it("shows 'Queued — position N in the queue' with a Run next button", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    renderWithClient(<QueueStatusStrip paperId="p1" queue={makeQueue({ position: 3 })} />);
    const strip = screen.getByTestId("queue-status-strip");
    expect(strip).toHaveAttribute("data-queue-state", "queued");
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent(
      "Queued — position 3 in the queue",
    );
    const runNext = screen.getByRole("button", { name: "Run next" });
    await userEvent.click(runNext);
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: { priority: 101 }, // bumpPriority(empty overview) fallback
      }),
    );
  });

  it("shows 'Processing — step X' while running, without a position", () => {
    renderWithClient(
      <QueueStatusStrip
        paperId="p1"
        queue={makeQueue({ state: "running", current_step: "parse", position: null })}
      />,
    );
    expect(screen.getByTestId("queue-status-strip")).toHaveAttribute(
      "data-queue-state",
      "running",
    );
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent("Processing — parse");
    expect(screen.queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });

  it("shows 'Waiting for a PDF' when parked", () => {
    renderWithClient(
      <QueueStatusStrip paperId="p1" queue={makeQueue({ state: "parked", position: null })} />,
    );
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent("Waiting for a PDF");
  });

  it("shows 'Failed: <error>' with a Retry button that re-enqueues the item", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    renderWithClient(
      <QueueStatusStrip
        paperId="p1"
        queue={makeQueue({
          state: "failed",
          position: null,
          last_error: "GROBID returned 500: corrupt PDF",
        })}
      />,
    );
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent(
      "Failed: GROBID returned 500: corrupt PDF",
    );
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: {}, // empty body = retry the failed item
      }),
    );
  });
});

describe("QueueStatusStrip — live SSE updates", () => {
  it("follows queue.item/queue.step events via a detail refetch, and analysis.substep for the sub-step", async () => {
    const detail = { current: makeDetail({ id: "p1", queue: makeQueue({ position: 2 }) }) };
    installDetailBackend(detail);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    renderWithClient(<Harness paperId="p1" />, queryClient);

    // initial load: queued at position 2
    expect(await screen.findByTestId("queue-status-strip-text")).toHaveTextContent(
      "Queued — position 2 in the queue",
    );
    const source = MockEventSource.instances[0];
    if (source === undefined) throw new Error("no EventSource instance");

    // the item gets claimed and starts the analyze step: queue.item (running) + queue.step
    detail.current = makeDetail({
      id: "p1",
      queue: makeQueue({ state: "running", current_step: "analyze", position: null }),
    });
    act(() => {
      source.emit("queue.item", {
        type: "queue.item",
        item_id: "item-9",
        paper_id: "p1",
        state: "running",
        priority: 40,
        error: null,
      });
    });
    act(() => {
      source.emit("queue.step", {
        type: "queue.step",
        item_id: "item-9",
        paper_id: "p1",
        step: "analyze",
        started_at: "2026-11-29T12:00:00Z",
      });
    });
    await waitFor(() =>
      expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent("Processing — analyze"),
    );

    // during analyze, the sub-step events refine the strip live
    act(() => {
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "item-9",
        paper_id: "p1",
        substep: "summarize",
      });
    });
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent(
      "Processing — analyze · Summarize",
    );

    // another paper's sub-step events are ignored
    act(() => {
      source.emit("analysis.substep", {
        type: "analysis.substep",
        item_id: "item-other",
        paper_id: "other",
        substep: "embed",
      });
    });
    expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent(
      "Processing — analyze · Summarize",
    );

    // the item fails: queue.item (failed) → the refetched detail shows the error + Retry
    detail.current = makeDetail({
      id: "p1",
      queue: makeQueue({
        state: "failed",
        position: null,
        last_error: "LLM output failed validation twice",
      }),
    });
    act(() => {
      source.emit("queue.item", {
        type: "queue.item",
        item_id: "item-9",
        paper_id: "p1",
        state: "failed",
        priority: 40,
        error: "LLM output failed validation twice",
      });
    });
    await waitFor(() =>
      expect(screen.getByTestId("queue-status-strip-text")).toHaveTextContent(
        "Failed: LLM output failed validation twice",
      ),
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });
});
