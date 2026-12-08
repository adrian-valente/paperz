/**
 * The paper header's status line (A4; design §6.7, §9.4): nothing when the paper is ready and
 * nothing runs; one line while something runs or waits ("Queued · position N" with Run next,
 * "Analyzing · summary, step 2 of 7", "Waiting for a PDF" with Upload PDF, an upload in flight)
 * or failed (the error and Retry). Updates live from SSE without a reload: `usePaperLive`
 * refreshes the detail on queue events and gives the analyze sub-step (events published by the
 * app's one stream, `publishLiveEvent`).
 */
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { publishLiveEvent } from "@/components/layout/live-events";
import { PaperStatusLine, type PaperLocalActivity } from "@/components/papers/paper-status-line";
import { renderInRouter } from "@/components/papers/test-router";
import { usePaperLive } from "@/components/papers/use-paper-live";
import {
  EMPTY_QUEUE_OVERVIEW,
  installDomStubs,
  makeDetail,
  mockApi,
  ok,
} from "@/components/papers/test-mocks";
import { usePaper, type PaperDetail, type PaperQueueStatus } from "@/components/papers/use-papers";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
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


const IDLE: PaperLocalActivity = {
  upload: { pending: false, fileName: null, error: null, dismiss: () => undefined },
  reprocess: { error: null, dismiss: () => undefined, retryAnalysis: () => undefined },
};

function line(paper: PaperDetail, local: PaperLocalActivity = IDLE, onPickPdf = () => undefined) {
  return renderInRouter(<PaperStatusLine paper={paper} substep={null} local={local} onPickPdf={onPickPdf} />);
}

/** The status line the way the paper page renders it: from the live detail query and
 * `usePaperLive`. The fake GET reads `detail.current`, so the test can "commit" a new queue state
 * before emitting the event. */
function Harness({ paperId }: { paperId: string }) {
  const query = usePaper(paperId);
  const live = usePaperLive(paperId, query.data?.queue ?? null);
  if (query.data == null) return null;
  return <PaperStatusLine paper={query.data} substep={live.substep} local={IDLE} onPickPdf={() => undefined} />;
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

describe("PaperStatusLine — states", () => {
  it("renders nothing when the paper is ready and nothing is queued", async () => {
    await line(makeDetail({ queue: null, analysis_status: "done" }));
    expect(screen.queryByTestId("paper-status-line")).not.toBeInTheDocument();
  });

  it("shows 'Queued · position N' with Run next", async () => {
    mockApi.GET.mockImplementation(() => Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW)));
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    await line(makeDetail({ id: "p1", queue: makeQueue({ position: 3 }) }));
    const status = screen.getByTestId("paper-status-line");
    expect(status).toHaveAttribute("data-tone", "waiting");
    expect(status).toHaveTextContent("Queued·position 3·Run next·Activity");
    await userEvent.click(screen.getByRole("button", { name: "Run next" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: { priority: 101 }, // bumpPriority(empty overview) fallback
      }),
    );
  });

  it("shows the running step with its place in the pipeline and a link to Activity", async () => {
    await line(makeDetail({ queue: makeQueue({ state: "running", current_step: "parse", position: null }) }));
    const status = screen.getByTestId("paper-status-line");
    expect(status).toHaveAttribute("data-tone", "running");
    expect(status).toHaveTextContent("Parsing the PDF·step 3 of 5");
    expect(screen.getByRole("link", { name: /Activity/ })).toHaveAttribute("href", "/queue");
    expect(screen.queryByRole("button", { name: "Run next" })).not.toBeInTheDocument();
  });

  it("shows 'Waiting for a PDF' with Upload PDF when parked", async () => {
    const onPickPdf = vi.fn();
    await line(makeDetail({ queue: makeQueue({ state: "parked", position: null }) }), IDLE, onPickPdf);
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Waiting for a PDF");
    await userEvent.click(screen.getByRole("button", { name: "Upload PDF" }));
    expect(onPickPdf).toHaveBeenCalled();
  });

  it("shows a failed item's error with Retry, which re-enqueues it", async () => {
    mockApi.PATCH.mockResolvedValue(ok({ id: "item-9" }));
    await line(
      makeDetail({
        queue: makeQueue({ state: "failed", position: null, last_error: "GROBID returned 500: corrupt PDF" }),
      }),
    );
    const status = screen.getByTestId("paper-status-line");
    expect(status).toHaveAttribute("data-tone", "failed");
    expect(status).toHaveTextContent("Failed·GROBID returned 500: corrupt PDF");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith("/api/v1/queue/items/{item_id}", {
        params: { path: { item_id: "item-9" } },
        body: {}, // empty body = retry the failed item
      }),
    );
  });

  it("offers Retry for a failed analysis with nothing queued", async () => {
    const retryAnalysis = vi.fn();
    await line(makeDetail({ queue: null, analysis_status: "failed" }), {
      ...IDLE,
      reprocess: { ...IDLE.reprocess, retryAnalysis },
    });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Analysis failed");
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(retryAnalysis).toHaveBeenCalled();
  });

  it("shows an upload in flight, then its error with Dismiss", async () => {
    const paper = makeDetail({ queue: null });
    const first = await line(paper, { ...IDLE, upload: { ...IDLE.upload, pending: true, fileName: "paper.pdf" } });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Uploading PDF·paper.pdf");
    first.unmount();
    const dismiss = vi.fn();
    await line(paper, { ...IDLE, upload: { pending: false, fileName: "paper.pdf", error: "File too large", dismiss } });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Upload failed·File too large");
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(dismiss).toHaveBeenCalled();
  });

  it("shows a refused reprocess (409) until dismissed", async () => {
    await line(makeDetail({ queue: null }), {
      ...IDLE,
      reprocess: { ...IDLE.reprocess, error: "An open queue item already exists for this paper" },
    });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent(
      "Could not reprocess·An open queue item already exists for this paper",
    );
  });
});

describe("PaperStatusLine — live SSE updates", () => {
  it("follows queue events through a detail refetch, and analysis.substep for the sub-step", async () => {
    const detail = { current: makeDetail({ id: "p1", queue: makeQueue({ position: 2 }) }) };
    installDetailBackend(detail);
    await renderInRouter(<Harness paperId="p1" />);

    expect(await screen.findByTestId("paper-status-line")).toHaveTextContent("position 2");

    // The item is claimed and starts the analyze step.
    detail.current = makeDetail({
      id: "p1",
      queue: makeQueue({ state: "running", current_step: "analyze", position: null }),
    });
    act(() => {
      publishLiveEvent({ type: "queue.item", item_id: "item-9", paper_id: "p1", state: "running", priority: 40, error: null });
    });
    act(() => {
      publishLiveEvent({ type: "queue.step", item_id: "item-9", paper_id: "p1", step: "analyze", started_at: "2026-11-29T12:00:00Z" });
    });
    await waitFor(() => expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Analyzing"));

    // The sub-step events refine the line live; another paper's are ignored.
    act(() => {
      publishLiveEvent({ type: "analysis.substep", item_id: "item-9", paper_id: "p1", substep: "summarize" });
    });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("Analyzing·summary, step 2 of 7");
    act(() => {
      publishLiveEvent({ type: "analysis.substep", item_id: "item-other", paper_id: "other", substep: "embed" });
    });
    expect(screen.getByTestId("paper-status-line")).toHaveTextContent("summary, step 2 of 7");

    // The item fails: the refetched detail shows the error and Retry.
    detail.current = makeDetail({
      id: "p1",
      queue: makeQueue({ state: "failed", position: null, last_error: "LLM output failed validation twice" }),
    });
    act(() => {
      publishLiveEvent({ type: "queue.item", item_id: "item-9", paper_id: "p1", state: "failed", priority: 40, error: "LLM output failed validation twice" });
    });
    await waitFor(() =>
      expect(screen.getByTestId("paper-status-line")).toHaveTextContent("LLM output failed validation twice"),
    );
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();

    // Done: the line disappears.
    detail.current = makeDetail({ id: "p1", queue: null, analysis_status: "done" });
    act(() => {
      publishLiveEvent({ type: "queue.item", item_id: "item-9", paper_id: "p1", state: "done", priority: 40, error: null });
    });
    await waitFor(() => expect(screen.queryByTestId("paper-status-line")).not.toBeInTheDocument());
  });
});
