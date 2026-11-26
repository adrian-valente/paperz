import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";

import { EVENT_TYPES } from "@/lib/events";
import { EVENTS_URL, reconnectDelayMs, useEvents, type UseEventsOptions } from "@/lib/use-events";

/** Minimal EventSource stand-in: records instances, lets tests drive open/error/message. */
class MockEventSource {
  static instances: MockEventSource[] = [];

  readonly url: string;
  readyState = 0;
  closed = false;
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

  removeEventListener(type: string, callback: (ev: MessageEvent) => void): void {
    this.listeners.get(type)?.delete(callback);
  }

  close(): void {
    this.closed = true;
    this.readyState = 2;
  }

  // --- test helpers ---------------------------------------------------------------

  emitOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitError(): void {
    this.onerror?.(new Event("error"));
  }

  emit(type: string, data: unknown): void {
    const message = { data: JSON.stringify(data) } as MessageEvent;
    for (const callback of this.listeners.get(type) ?? []) callback(message);
  }

  emitMessage(data: unknown): void {
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent);
  }

  emitRaw(data: string): void {
    this.onmessage?.({ data } as MessageEvent);
  }
}

let queryClient: QueryClient;
let invalidateSpy: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  MockEventSource.instances = [];
  vi.stubGlobal("EventSource", MockEventSource);
  // Deterministic jitter: delay = full exponential value.
  vi.spyOn(Math, "random").mockReturnValue(1);
  vi.useFakeTimers();
  queryClient = new QueryClient();
  invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  queryClient.clear();
});

function setup(initialProps: UseEventsOptions = {}) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  return renderHook((props: UseEventsOptions) => useEvents(props), {
    wrapper,
    initialProps,
  });
}

function currentSource(): MockEventSource {
  const source = MockEventSource.instances.at(-1);
  if (!source) throw new Error("no EventSource was created");
  return source;
}

describe("useEvents connection", () => {
  it("opens /api/v1/events and subscribes to every event type plus plain messages", () => {
    const { result } = setup();
    expect(MockEventSource.instances).toHaveLength(1);
    const source = currentSource();
    expect(source.url).toBe(EVENTS_URL);
    expect([...source.listeners.keys()].sort()).toEqual([...EVENT_TYPES].sort());
    expect(source.onmessage).not.toBeNull();

    act(() => source.emitOpen());
    expect(result.current.status).toBe("open");
    expect(result.current.attempts).toBe(1);
  });

  it("does not connect when disabled", () => {
    setup({ enabled: false });
    expect(MockEventSource.instances).toHaveLength(0);
  });

  it("closes the stream on unmount and does not reconnect", () => {
    const { unmount } = setup();
    const source = currentSource();
    unmount();
    expect(source.closed).toBe(true);
    act(() => {
      vi.advanceTimersByTime(120_000);
    });
    expect(MockEventSource.instances).toHaveLength(1);
  });
});

describe("useEvents event handling", () => {
  it("invalidates the queue key on named queue events and exposes lastEvent", () => {
    const { result } = setup();
    const source = currentSource();
    act(() => source.emitOpen());
    act(() =>
      source.emit("queue.item", {
        type: "queue.item",
        item_id: "item-1",
        paper_id: "paper-1",
        state: "running",
        priority: 100,
        error: null,
      }),
    );
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["queue"] });
    expect(result.current.lastEvent).toMatchObject({ type: "queue.item", item_id: "item-1" });
  });

  it("invalidates papers on paper.status, accepting unnamed message events too", () => {
    setup();
    const source = currentSource();
    act(() => source.emitOpen());
    act(() => source.emit("paper.status", { type: "paper.status", paper_id: "p", status: "ready" }));
    act(() => source.emitMessage({ type: "exploration_run", run_id: "r", seed_paper_id: "p", state: "active", counts: {} }));
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["papers"] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["exploration-runs"] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["queue"] });
  });

  it("ignores malformed payloads without throwing", () => {
    setup();
    const source = currentSource();
    act(() => source.emitOpen());
    invalidateSpy.mockClear();
    act(() => source.emitRaw("not json at all"));
    act(() => source.emitMessage({ nope: true }));
    act(() => source.emitMessage({ type: "made.up" }));
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it("forwards events to the onEvent callback", () => {
    const onEvent = vi.fn();
    setup({ onEvent });
    const source = currentSource();
    act(() => source.emitOpen());
    const event = { type: "source.paused", source: "s2", until: null } as const;
    act(() => source.emit("source.paused", event));
    expect(onEvent).toHaveBeenCalledWith(event);
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ["sources"] });
  });
});

describe("useEvents reconnect with backoff", () => {
  it("reconnects after an error with exponential backoff, reset by a successful open", () => {
    const { result } = setup();
    const first = currentSource();
    act(() => first.emitError());
    expect(first.closed).toBe(true);

    // First retry: floor 500 ms (jitter mocked to 1). No open in between, so the counter grows.
    act(() => {
      vi.advanceTimersByTime(499);
    });
    expect(MockEventSource.instances).toHaveLength(1);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(MockEventSource.instances).toHaveLength(2);
    expect(result.current.attempts).toBe(2);
    expect(result.current.status).toBe("reconnecting");

    // Second consecutive failure: 1000 ms.
    const second = currentSource();
    act(() => second.emitError());
    act(() => {
      vi.advanceTimersByTime(999);
    });
    expect(MockEventSource.instances).toHaveLength(2);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(MockEventSource.instances).toHaveLength(3);
    expect(result.current.attempts).toBe(3);

    // A successful open resets the backoff to the floor.
    const third = currentSource();
    act(() => third.emitOpen());
    expect(result.current.status).toBe("open");
    act(() => third.emitError());
    act(() => {
      vi.advanceTimersByTime(499);
    });
    expect(MockEventSource.instances).toHaveLength(3);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(MockEventSource.instances).toHaveLength(4);
  });

  it("honours a custom url", () => {
    setup({ url: "/api/v1/events?since=1" });
    expect(currentSource().url).toBe("/api/v1/events?since=1");
  });
});

describe("reconnectDelayMs", () => {
  it("grows exponentially from the floor and is capped at the ceiling", () => {
    vi.spyOn(Math, "random").mockReturnValue(1);
    expect(reconnectDelayMs(1, 500, 30_000)).toBe(500);
    expect(reconnectDelayMs(2, 500, 30_000)).toBe(1_000);
    expect(reconnectDelayMs(3, 500, 30_000)).toBe(2_000);
    expect(reconnectDelayMs(20, 500, 30_000)).toBe(30_000);
  });

  it("jitters between half and full delay", () => {
    vi.spyOn(Math, "random").mockReturnValue(0);
    expect(reconnectDelayMs(1, 500, 30_000)).toBe(250);
    vi.spyOn(Math, "random").mockReturnValue(1);
    expect(reconnectDelayMs(1, 500, 30_000)).toBe(500);
  });
});
