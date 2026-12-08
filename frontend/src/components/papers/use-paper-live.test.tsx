/**
 * `usePaperLive` (the paper page's subscription to the app's one SSE stream): the running analyze
 * sub-step comes from `analysis.substep` events of this paper and of its current queue item only;
 * queue events refresh the paper detail (positions move when other papers' items are claimed).
 * Events arrive through `publishLiveEvent` (what the root layout's stream calls); the hook never
 * opens an `EventSource` of its own.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen } from "@testing-library/react";

import { publishLiveEvent } from "@/components/layout/live-events";
import type { PaperQueueStatus } from "@/components/papers/use-papers";
import { usePaperLive } from "@/components/papers/use-paper-live";
import { queryKeys } from "@/lib/query-keys";

/** Counts the `EventSource`s opened: the page must reuse the app's one stream. */
const opened = vi.fn();
class CountingEventSource {
  constructor(url: string) {
    opened(url);
  }
  addEventListener(): void {}
  close(): void {}
}

const RUNNING_ANALYZE: PaperQueueStatus = {
  item_id: "item-1",
  kind: "reprocess",
  state: "running",
  current_step: "analyze",
  priority: 80,
  depth: 0,
  position: null,
  attempts: 1,
  last_error: null,
  enqueued_at: "2026-12-07T10:00:00Z",
  started_at: "2026-12-07T10:01:00Z",
};

function Probe({ queue }: { queue: PaperQueueStatus | null }) {
  const { substep } = usePaperLive("p1", queue);
  return <span data-testid="substep">{substep ?? "none"}</span>;
}

function substepEvent(paperId: string, itemId: string, substep: string) {
  return { type: "analysis.substep" as const, paper_id: paperId, item_id: itemId, substep };
}

beforeEach(() => {
  opened.mockClear();
  vi.stubGlobal("EventSource", CountingEventSource);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("usePaperLive", () => {
  it("follows the analyze sub-steps of this paper's running item, and ignores other papers and items", () => {
    const queryClient = new QueryClient();
    render(
      <QueryClientProvider client={queryClient}>
        <Probe queue={RUNNING_ANALYZE} />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("substep")).toHaveTextContent("none");
    act(() => publishLiveEvent(substepEvent("p1", "item-1", "summarize")));
    expect(screen.getByTestId("substep")).toHaveTextContent("summarize");
    act(() => publishLiveEvent(substepEvent("other", "item-2", "embed")));
    expect(screen.getByTestId("substep")).toHaveTextContent("summarize");
    act(() => publishLiveEvent(substepEvent("p1", "old-item", "embed")));
    expect(screen.getByTestId("substep")).toHaveTextContent("none");
    // The shared stream is the root layout's: the hook opens none.
    expect(opened).not.toHaveBeenCalled();
  });

  it("shows no sub-step unless the item runs analyze", () => {
    const queryClient = new QueryClient();
    const { rerender } = render(
      <QueryClientProvider client={queryClient}>
        <Probe queue={RUNNING_ANALYZE} />
      </QueryClientProvider>,
    );
    act(() => publishLiveEvent(substepEvent("p1", "item-1", "label")));
    expect(screen.getByTestId("substep")).toHaveTextContent("label");
    rerender(
      <QueryClientProvider client={queryClient}>
        <Probe queue={{ ...RUNNING_ANALYZE, current_step: "explore" }} />
      </QueryClientProvider>,
    );
    expect(screen.getByTestId("substep")).toHaveTextContent("none");
  });

  it("refreshes the paper detail on every queue event", () => {
    const queryClient = new QueryClient();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    render(
      <QueryClientProvider client={queryClient}>
        <Probe queue={null} />
      </QueryClientProvider>,
    );
    act(() =>
      publishLiveEvent({ type: "queue.item", item_id: "x", paper_id: "someone-else", state: "running", priority: 1, error: null }),
    );
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.papers.detail("p1") });
  });

  it("stops listening when the page unmounts", () => {
    const queryClient = new QueryClient();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");
    const { unmount } = render(
      <QueryClientProvider client={queryClient}>
        <Probe queue={null} />
      </QueryClientProvider>,
    );
    unmount();
    publishLiveEvent({ type: "queue.step", item_id: "x", paper_id: "p1", step: "parse", started_at: "2026-12-07T10:00:00Z" });
    expect(invalidate).not.toHaveBeenCalled();
  });
});
