/**
 * Delete-paper flow tests: the More menu's "Delete paper…" item (last, destructive), the confirm
 * dialog (`DeletePaperDialog`) for different impacts — skeleton while the impact loads, only the
 * non-zero items, the `processing` case with Delete disabled, the inline error with no double
 * submit — the success flow (the paper's queries removed, lists/counts/labels/graph/queue
 * invalidated, navigation back to the list the user came from, the `Deleted "…"` toast), Delete on
 * the failure status line, and the deleted state on the paper page from an SSE `paper.deleted`
 * event. API mocked via `@/lib/api`.
 */
import { useState } from "react";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { publishLiveEvent } from "@/components/layout/live-events";
import { DeletePaperDialog } from "@/components/papers/delete-paper-dialog";
import { PaperActions } from "@/components/papers/paper-actions";
import { rememberPaperList } from "@/components/papers/paper-list-context";
import { PaperStatusLine, type PaperLocalActivity } from "@/components/papers/paper-status-line";
import { renderInRouter } from "@/components/papers/test-router";
import {
  EMPTY_QUEUE_OVERVIEW,
  fail,
  installDomStubs,
  makeDetail,
  mockApi,
  ok,
} from "@/components/papers/test-mocks";
import { queryKeys } from "@/lib/query-keys";
import { createAppRouter } from "@/router";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { render } from "@testing-library/react";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

vi.mock("@/api/auth-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/api/auth-api")>();
  return { ...actual, fetchMe: vi.fn(), fetchSetupRequired: vi.fn() };
});

import * as authApi from "@/api/auth-api";

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
  mockFetchMe.mockResolvedValue({
    id: "11111111-1111-4111-8111-111111111111",
    email: "ada@example.org",
    name: "Ada",
    role: "admin",
    created_at: "2026-11-26T10:00:00Z",
  });
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
});

const PAPER = makeDetail({
  id: "p1",
  title: "Attention Is All You Need",
  in_library: true,
  status: "ready",
});

const IDLE: PaperLocalActivity = {
  upload: { pending: false, fileName: null, error: null, dismiss: () => undefined },
  reprocess: { error: null, dismiss: () => undefined, retryAnalysis: () => undefined },
};

function impact(overrides: Partial<PaperDeletionImpactBody> = {}): PaperDeletionImpactBody {
  return {
    title: "Attention Is All You Need",
    landing_url: null,
    annotations: 0,
    annotations_by_others: 0,
    has_own_note: false,
    other_notes: [],
    labels: [],
    citing_library_papers: [],
    processing: false,
    ...overrides,
  };
}

type PaperDeletionImpactBody = {
  title: string | null;
  landing_url: string | null;
  annotations: number;
  annotations_by_others: number;
  has_own_note: boolean;
  other_notes: string[];
  labels: { label_id: string; name: string; pool_id: string }[];
  citing_library_papers: string[];
  processing: boolean;
};

function mockImpact(body: PaperDeletionImpactBody) {
  mockApi.GET.mockImplementation((path: string) => {
    if (path === "/api/v1/papers/{paper_id}/deletion-impact") return Promise.resolve(ok(body));
    if (path === "/api/v1/queue") return Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW));
    return Promise.resolve(ok({}));
  });
}

function deleteOk() {
  mockApi.DELETE.mockResolvedValue({
    data: undefined,
    error: undefined,
    response: new Response(null, { status: 204 }),
  });
}

function fakeToast() {
  return { show: vi.fn(), element: null };
}

/** The dialog with real open state (so a successful delete closes it, like on the paper page). */
function Harness({ toast }: { toast: ReturnType<typeof fakeToast> }) {
  const [open, setOpen] = useState(true);
  return <DeletePaperDialog paper={PAPER} open={open} onOpenChange={setOpen} toast={toast} />;
}

async function renderDialog(toast = fakeToast()) {
  const view = await renderInRouter(<Harness toast={toast} />);
  return { ...view, toast };
}

describe("PaperActions — the More menu's Delete item", () => {
  it('shows "Delete paper…" as the last menu item, in the destructive variant, and opens the dialog', async () => {
    const onDelete = vi.fn();
    await renderInRouter(
      <PaperActions
        paper={PAPER}
        onNote={() => undefined}
        onReprocess={() => undefined}
        reprocessing={false}
        onPickPdf={() => undefined}
        uploading={false}
        onCopyCitationKey={() => undefined}
        onDelete={onDelete}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "More actions" }));
    const item = await screen.findByRole("menuitem", { name: "Delete paper…" });
    expect(item).toHaveAttribute("data-variant", "destructive");
    // Last item of the menu.
    const items = screen.getAllByRole("menuitem");
    expect(items[items.length - 1]).toBe(item);
    await userEvent.click(item);
    expect(onDelete).toHaveBeenCalledTimes(1);
  });
});

describe("DeletePaperDialog — content", () => {
  it("shows the title and only the non-zero impact items", async () => {
    mockImpact(
      impact({
        annotations: 3,
        annotations_by_others: 2,
        has_own_note: true,
        labels: [
          { label_id: "l1", name: "Transformers", pool_id: "pool1" },
          { label_id: "l2", name: "Attention", pool_id: "pool1" },
        ],
        citing_library_papers: ["c1", "c2"],
      }),
    );
    await renderDialog();
    const dialog = await screen.findByTestId("delete-paper-dialog");
    expect(dialog).toHaveTextContent("Delete this paper?");
    expect(screen.getByTestId("delete-paper-name")).toHaveTextContent("Attention Is All You Need");
    const impactBox = screen.getByTestId("delete-paper-impact");
    expect(impactBox).toHaveTextContent("its PDF and analysis");
    expect(impactBox).toHaveTextContent("2 labels");
    expect(impactBox).toHaveTextContent("your note");
    expect(impactBox).toHaveTextContent("3 annotations (2 by other people)");
    expect(impactBox).toHaveTextContent("2 papers in your library cite it: they keep the reference as written");
  });

  it("shows only the PDF-and-analysis line when nothing else is lost", async () => {
    mockImpact(impact());
    await renderDialog();
    const impactBox = await screen.findByTestId("delete-paper-impact");
    expect(impactBox).toHaveTextContent("its PDF and analysis");
    expect(impactBox).not.toHaveTextContent("labels");
    expect(impactBox).not.toHaveTextContent("note");
    expect(impactBox).not.toHaveTextContent("annotation");
    expect(impactBox).not.toHaveTextContent("cite it");
  });

  it("shows the landing URL for an untitled paper", async () => {
    const untitled = makeDetail({ id: "p1", title: null, in_library: true, status: "failed" });
    mockImpact(impact({ title: null, landing_url: "https://www.alphaxiv.org/abs/2611.mistral-large-4" }));
    await renderInRouter(<DeletePaperDialog paper={untitled} open onOpenChange={() => undefined} toast={fakeToast()} />);
    expect(await screen.findByTestId("delete-paper-name")).toHaveTextContent(
      "https://www.alphaxiv.org/abs/2611.mistral-large-4",
    );
  });

  it("shows a skeleton line while the impact loads", async () => {
    mockApi.GET.mockImplementation(
      () => new Promise(() => {}), // never resolves
    );
    await renderDialog();
    expect(await screen.findByTestId("delete-paper-impact-skeleton")).toBeInTheDocument();
  });

  it("disables Delete and says so while the paper is processing", async () => {
    mockImpact(impact({ processing: true }));
    await renderDialog();
    const confirm = await screen.findByTestId("delete-paper-confirm");
    expect(confirm).toBeDisabled();
    expect(screen.getByTestId("delete-paper-processing")).toHaveTextContent("being processed");
    // Cancel still works and stays the default focus.
    const cancel = screen.getByRole("button", { name: "Cancel" });
    expect(cancel).toHaveFocus();
  });
});

describe("DeletePaperDialog — submit", () => {
  it("DELETEs once (no double submit), then removes the paper's queries, invalidates the rest, navigates and toasts", async () => {
    mockImpact(impact());
    deleteOk();
    rememberPaperList({ label: "Library", href: "/", ids: ["p1", "p2"] });
    const { queryClient, router, toast } = await renderDialog();
    // The paper's queries are in the cache before the delete.
    queryClient.setQueryData(queryKeys.papers.detail("p1"), PAPER);
    queryClient.setQueryData(queryKeys.papers.citations("p1", "out"), { items: [] });
    queryClient.setQueryData(queryKeys.papers.notes("p1"), { note_md: null, updated_at: null });
    queryClient.setQueryData(queryKeys.papers.deletionImpact("p1"), impact());
    queryClient.setQueryData(queryKeys.annotations.paper("p1"), { items: [] });
    queryClient.setQueryData(queryKeys.papers.counts(), { all: 2, needs_pdf: 0, labels: {} });

    const confirm = await screen.findByTestId("delete-paper-confirm");
    await userEvent.click(confirm);
    await userEvent.click(confirm); // a second click while pending must not submit twice
    await waitFor(() => expect(mockApi.DELETE).toHaveBeenCalledTimes(1));
    expect(mockApi.DELETE).toHaveBeenCalledWith("/api/v1/papers/{paper_id}", {
      params: { path: { paper_id: "p1" } },
    });

    await waitFor(() => expect(queryClient.getQueryData(queryKeys.papers.detail("p1"))).toBeUndefined());
    expect(queryClient.getQueryData(queryKeys.papers.citations("p1", "out"))).toBeUndefined();
    expect(queryClient.getQueryData(queryKeys.papers.notes("p1"))).toBeUndefined();
    expect(queryClient.getQueryData(queryKeys.papers.deletionImpact("p1"))).toBeUndefined();
    expect(queryClient.getQueryData(queryKeys.annotations.paper("p1"))).toBeUndefined();
    // The library list, counts, labels, graph and queue are invalidated.
    expect(queryClient.getQueryState(queryKeys.papers.counts())?.isInvalidated).toBe(true);
    expect(queryClient.getQueryState(queryKeys.papers.list({}))?.isInvalidated ?? true).toBe(true);
    expect(queryClient.getQueryState(queryKeys.labels.all)?.isInvalidated ?? true).toBe(true);
    expect(queryClient.getQueryState(["graph"])?.isInvalidated ?? true).toBe(true);
    expect(queryClient.getQueryState(queryKeys.queue())?.isInvalidated ?? true).toBe(true);
    // Navigated back to the recorded list, with the toast.
    await waitFor(() => expect(router.state.location.href).toBe("/"));
    expect(toast.show).toHaveBeenCalledWith('Deleted "Attention Is All You Need"');
  });

  it("shows the error inline and keeps the dialog open on a 409 (e.g. the item started running)", async () => {
    mockImpact(impact());
    mockApi.DELETE.mockResolvedValue(fail(409, "paper is being processed right now; drop the queue item or wait"));
    const { toast } = await renderDialog();
    await userEvent.click(await screen.findByTestId("delete-paper-confirm"));
    const error = await screen.findByTestId("delete-paper-error");
    expect(error).toHaveTextContent("paper is being processed right now");
    expect(screen.getByTestId("delete-paper-dialog")).toBeInTheDocument();
    expect(toast.show).not.toHaveBeenCalled();
    // The button is usable again after the failure.
    expect(screen.getByTestId("delete-paper-confirm")).toBeEnabled();
  });
});

describe("PaperStatusLine — Delete on the failure line", () => {
  it('offers Delete next to Retry when the queue item failed', async () => {
    mockApi.GET.mockImplementation((path: string) => {
      if (path === "/api/v1/queue") return Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW));
      return Promise.resolve(ok({}));
    });
    const onDelete = vi.fn();
    const failed = makeDetail({
      id: "p1",
      status: "failed",
      queue: {
        item_id: "item-1",
        kind: "process",
        state: "failed",
        current_step: null,
        priority: 40,
        position: null,
        attempts: 1,
        last_error: "resolve failed: no metadata found",
        enqueued_at: "2026-11-25T17:45:00Z",
        started_at: null,
      },
    });
    await renderInRouter(
      <PaperStatusLine paper={failed} substep={null} local={IDLE} onPickPdf={() => undefined} onDelete={onDelete} />,
    );
    const line = await screen.findByTestId("paper-status-line");
    expect(line).toHaveTextContent("Failed");
    await userEvent.click(screen.getByRole("button", { name: "Delete" }));
    expect(onDelete).toHaveBeenCalledTimes(1);
  });

  it("offers no Delete when there is nothing to delete from (ready paper, no line)", async () => {
    await renderInRouter(
      <PaperStatusLine
        paper={makeDetail({ id: "p1", status: "ready", queue: null, analysis_status: "done" })}
        substep={null}
        local={IDLE}
        onPickPdf={() => undefined}
        onDelete={() => undefined}
      />,
    );
    expect(screen.queryByTestId("paper-status-line")).not.toBeInTheDocument();
  });
});

describe("PaperPage — the deleted state from SSE", () => {
  it("switches to 'This paper was deleted' on a paper.deleted event for the open paper", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: ["/papers/p1"] }));
    mockApi.GET.mockImplementation((path: string, options?: unknown) => {
      if (path === "/api/v1/papers/{paper_id}") {
        const paperId = (options as { params?: { path?: { paper_id?: string } } })?.params?.path?.paper_id;
        return Promise.resolve(ok(paperId === "p1" ? PAPER : null));
      }
      if (path === "/api/v1/papers") return Promise.resolve(ok({ items: [PAPER], next_cursor: null }));
      if (path === "/api/v1/papers/counts") return Promise.resolve(ok({ all: 1, needs_pdf: 0, labels: {} }));
      if (path === "/api/v1/queue") return Promise.resolve(ok(EMPTY_QUEUE_OVERVIEW));
      if (path === "/api/v1/label-pools") return Promise.resolve(ok([]));
      return Promise.resolve(ok({}));
    });
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
    await router.load();
    expect(await screen.findByRole("heading", { level: 1, name: "Attention Is All You Need" })).toBeInTheDocument();
    act(() => {
      publishLiveEvent({ type: "paper.deleted", paper_id: "p1" });
    });
    expect(await screen.findByTestId("paper-deleted")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "This paper was deleted" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the library" })).toHaveAttribute("href", "/library");
  });
});
