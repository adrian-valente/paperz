/**
 * The app's one SSE stream (sprint 5, W1): the root layout opens a single `EventSource` per tab
 * and publishes its events; the views that need the events themselves (the library's live
 * sub-step, the paper page's status line) subscribe with `useLiveEvent` instead of opening their
 * own stream.
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { publishLiveEvent, useLiveEvent } from "@/components/layout/live-events";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  TEST_USER,
} from "@/components/papers/test-mocks";
import type { PaperzEvent } from "@/lib/events";
import { findRow, renderAt } from "@/routes/library/library-test-helpers";
import { resetLiveSubsteps } from "@/routes/library/use-live-substeps";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

/** Records every `EventSource` the app opens and lets the test emit named events on it. */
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
  removeEventListener(): void {}
  close(): void {
    this.closed = true;
  }
  emit(type: string, data: unknown): void {
    const message = { data: JSON.stringify(data) } as MessageEvent;
    for (const callback of this.listeners.get(type) ?? []) callback(message);
  }
}

const ANALYZING = makeDetail({
  id: "paper-analyzing",
  title: "Deep Residual Learning",
  status: "analyzing",
  pdf_status: "found",
  queue: {
    item_id: "item-1",
    kind: "process",
    state: "running",
    current_step: "analyze",
    priority: 40,
    depth: 0,
    position: null,
    attempts: 1,
    last_error: null,
    enqueued_at: "2026-12-07T10:00:00Z",
    started_at: "2026-12-07T10:01:00Z",
  },
});

const SUBSTEP = {
  type: "analysis.substep",
  item_id: "item-1",
  paper_id: "paper-analyzing",
  substep: "summarize",
} as const;

/** The streams still open (not closed by an unmount). */
function openStreams(): MockEventSource[] {
  return MockEventSource.instances.filter((source) => !source.closed);
}

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  MockEventSource.instances = [];
  vi.stubGlobal("EventSource", MockEventSource);
  vi.mocked(authApi.fetchMe).mockResolvedValue(TEST_USER);
  vi.mocked(authApi.fetchSetupRequired).mockResolvedValue({ setup_required: false });
  window.sessionStorage.clear();
  installFakeBackend({ papers: [ANALYZING] });
});

afterEach(() => {
  vi.unstubAllGlobals();
  act(() => resetLiveSubsteps());
});

describe("useLiveEvent", () => {
  function Probe({ onEvent }: { onEvent: (event: PaperzEvent) => void }) {
    useLiveEvent(onEvent);
    return null;
  }

  it("hands every published event to the mounted subscribers, and stops on unmount", () => {
    const first = vi.fn();
    const second = vi.fn();
    const { unmount } = render(
      <>
        <Probe onEvent={first} />
        <Probe onEvent={second} />
      </>,
    );
    publishLiveEvent(SUBSTEP);
    expect(first).toHaveBeenCalledWith(SUBSTEP);
    expect(second).toHaveBeenCalledWith(SUBSTEP);
    unmount();
    publishLiveEvent(SUBSTEP);
    expect(first).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledTimes(1);
  });
});

describe("one live-event stream per tab", () => {
  it("feeds the library's live sub-step and the paper page's status line from the root's stream", async () => {
    // Every origin (F1: the default lists the seeds only; this paper was explored).
    renderAt("/library?seed=all");
    const row = await findRow("Deep Residual Learning");
    await waitFor(() => expect(openStreams()).toHaveLength(1));
    const [source] = openStreams();
    if (source === undefined) throw new Error("no EventSource was opened");

    // The library row follows the sub-step from the shared stream.
    act(() => source.emit("analysis.substep", SUBSTEP));
    expect(within(row).getByText("Analyzing · summary")).toBeInTheDocument();
    expect(MockEventSource.instances).toHaveLength(1);

    // Opening the paper keeps the same stream; its status line reads the same events.
    await userEvent.click(within(row).getByRole("link", { name: "Deep Residual Learning" }));
    const line = await screen.findByTestId("paper-status-line");
    act(() => source.emit("analysis.substep", { ...SUBSTEP, substep: "classify_citations" }));
    await waitFor(() => expect(line).toHaveTextContent("Analyzing·citation types"));
    expect(MockEventSource.instances).toHaveLength(1);
    expect(openStreams()).toEqual([source]);
  });
});
