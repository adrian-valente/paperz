/**
 * Reader-level tests for the annotations wiring (planning T47): through the real router with the
 * pdf.js fake, the reader mounts the annotation overlay on the pages, the sidebar in the
 * viewer's `sidebar` slot, shows the selection popover on a text selection (mouseup with a
 * selection inside a page's text layer), and applies the `?annotation=<id>` deep link once
 * (imperative `scrollToPage` + selection). Also: an `annotation.changed` invalidation refetches
 * the annotations while the reader is open.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  ARTIFACT_CURRENT,
  installAnnotationsApi,
  makeAnnotation,
} from "@/components/annotations/annotations-test-utils";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import { computePageLayout, fitScale } from "@/components/reader/zoom";
import { GAP_BASE } from "@/components/reader/PdfViewer";
import { queryKeysForEvent } from "@/lib/events";
import { queryKeys } from "@/lib/query-keys";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
  mockApi,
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

vi.mock("@/lib/pdfjs", async () => await import("@/components/reader/pdfjs-fake"));

const mockFetchMe = vi.mocked(authApi.fetchMe);
const mockFetchSetupRequired = vi.mocked(authApi.fetchSetupRequired);

const SEED = makeDetail({
  id: "seed-1",
  title: "Attention Is All You Need",
  status: "ready",
  pdf_status: "found",
  reader: { artifact_id: ARTIFACT_CURRENT, mime: "application/pdf", page_count: 3 },
});

const A_PAGE1 = makeAnnotation({ id: "ann-p1", page: 1, quote: "Page one highlight." });
const A_PAGE2 = makeAnnotation({
  id: "ann-p2",
  page: 2,
  quote: "Page two highlight.",
  rects: [{ x0: 0.2, y0: 0.5, x1: 0.8, y1: 0.52 }],
  color: "blue",
  note_md: "see this",
  author: { id: "u2", name: "Grace" },
  can_edit: false,
  can_delete: false,
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, queryClient };
}

function expectedLayout() {
  const sizes = Array.from({ length: pdfjsFake.numPages }, () => ({ width: 612, height: 792 }));
  const scale = fitScale(pdfjsFake.containerWidth, sizes);
  return computePageLayout(sizes, scale, GAP_BASE * scale);
}

function annotationGetCalls(): number {
  return mockApi.GET.mock.calls.filter(([path]) => path === "/api/v1/papers/{paper_id}/annotations").length;
}

/** Select the text of page `from`'s text layer span through page `to`'s (multi-page when different). */
function selectAcrossPages(from: number, to: number): void {
  const fromSpan = document.querySelector(`[data-reader-page="${from}"] .textLayer span`);
  const toSpan = document.querySelector(`[data-reader-page="${to}"] .textLayer span`);
  if (fromSpan == null || toSpan == null) throw new Error("page spans not rendered");
  const range = document.createRange();
  range.setStart(fromSpan.firstChild ?? fromSpan, 0);
  const endNode = toSpan.firstChild ?? toSpan;
  range.setEnd(endNode, endNode.textContent?.length ?? 0);
  // jsdom has no layout: give the range and the page element geometry.
  range.getClientRects = () => [new DOMRect(100, 200, 300, 20)] as unknown as DOMRectList;
  const pageElement = document.querySelector(`[data-reader-page="${from}"]`) as HTMLElement;
  pageElement.getBoundingClientRect = () => new DOMRect(0, 0, 612, 792);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

beforeAll(() => {
  installDomStubs();
  installReaderDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  pdfjsFake.reset();
  mockFetchMe.mockResolvedValue(TEST_USER);
  mockFetchSetupRequired.mockResolvedValue({ setup_required: false });
  installFakeBackend({ papers: [SEED] });
  installAnnotationsApi({ annotations: [A_PAGE1, A_PAGE2], currentArtifactId: ARTIFACT_CURRENT });
});

describe("ReaderPage annotations (T47)", () => {
  it("draws the annotations of each page in the overlay and lists them in the sidebar", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    // Sidebar (the viewer's sidebar slot).
    const sidebar = await screen.findByTestId("annotation-sidebar", undefined, { timeout: 5000 });
    expect(sidebar).toHaveTextContent("Page 1");
    expect(sidebar).toHaveTextContent("Page two highlight.");
    expect(sidebar).toHaveTextContent("Grace");
    // Overlay: the page-2 annotation's rect is drawn inside page 2's overlay at rect * page size.
    const overlay2 = await screen.findByTestId("page-overlay-2", undefined, { timeout: 5000 });
    const rect = overlay2.querySelector('[data-testid="annotation-rect-ann-p2-0"]') as HTMLElement;
    expect(rect).not.toBeNull();
    const layout = expectedLayout();
    const rectLeft = Number.parseFloat(rect.style.left);
    const rectTop = Number.parseFloat(rect.style.top);
    expect(rectLeft).toBeCloseTo(0.2 * layout.entries[1]!.width, 3);
    expect(rectTop).toBeCloseTo(0.5 * layout.entries[1]!.height, 3);
    // Page 1's annotation is on page 1's overlay, not page 2's.
    expect(overlay2.querySelector('[data-testid="annotation-rect-ann-p1-0"]')).toBeNull();
    expect(screen.getByTestId("page-overlay-1").querySelector('[data-testid="annotation-rect-ann-p1-0"]')).not.toBeNull();
  });

  it("applies the ?annotation=<id> deep link once: scrolls to the page + y0 and selects it", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read?annotation=ann-p2");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    const item = await screen.findByTestId("sidebar-annotation-ann-p2", undefined, { timeout: 5000 });
    await waitFor(() => expect(item).toHaveAttribute("data-selected", "true"), { timeout: 5000 });
    // Scrolled to page 2 at the annotation's y0 (imperative handle, once per document).
    const layout = expectedLayout();
    const expectedTop = layout.entries[1]!.top + 0.5 * layout.entries[1]!.height;
    await waitFor(() => expect(screen.getByTestId("reader-scroll").scrollTop).toBeCloseTo(expectedTop, 4), {
      timeout: 5000,
    });
    // The overlay rect of the deep-linked annotation is selected too.
    await waitFor(
      () =>
        expect(
          screen.getByTestId("page-overlay-2").querySelector('[data-testid="annotation-rect-ann-p2-0"]'),
        ).toHaveAttribute("data-selected", "true"),
      { timeout: 5000 },
    );
  });

  it("shows the popover on a text selection and creates the annotation on highlight", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    await screen.findByTestId("annotation-sidebar", undefined, { timeout: 5000 });
    selectAcrossPages(1, 1);
    fireEvent.mouseUp(screen.getByTestId("reader-scroll"));
    const popover = await screen.findByTestId("annotation-popover", undefined, { timeout: 5000 });
    expect(popover).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("popover-color-green"));
    await user.click(screen.getByTestId("popover-highlight"));
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    const body = (mockApi.POST.mock.calls[0]![1] as { body: Record<string, unknown> }).body;
    expect(body.page).toBe(1);
    expect(body.artifact_id).toBe(ARTIFACT_CURRENT);
    expect(body.color).toBe("green");
    expect(body.note_md).toBeNull();
    expect(body.quote).toContain("Text of page 1.");
    const rects = body.rects as { x0: number; y0: number; x1: number; y1: number }[];
    expect(rects[0]!.x0).toBeCloseTo(100 / 612, 6);
    expect(rects[0]!.y0).toBeCloseTo(200 / 792, 6);
    // The popover closed and the new annotation is drawn on page 1 (server row after the
    // optimistic one was swapped in).
    await waitFor(() => expect(screen.queryByTestId("annotation-popover")).not.toBeInTheDocument());
    await waitFor(
      () =>
        expect(
          screen.getByTestId("page-overlay-1").querySelector('[data-testid^="annotation-rect-ann-created-"]'),
        ).not.toBeNull(),
      { timeout: 5000 },
    );
  });

  it("reports a multi-page selection for its start page only, and says so in the popover", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    await screen.findByTestId("annotation-sidebar", undefined, { timeout: 5000 });
    selectAcrossPages(1, 2);
    fireEvent.mouseUp(screen.getByTestId("reader-scroll"));
    expect(await screen.findByTestId("popover-multipage-note", undefined, { timeout: 5000 })).toHaveTextContent(
      "only the part on page 1 is highlighted",
    );
  });

  it("refetches the annotations when an `annotation.changed` event invalidates the query", { timeout: 20000 }, async () => {
    const { queryClient } = renderAt("/papers/seed-1/read");
    await screen.findByTestId("annotation-sidebar", undefined, { timeout: 5000 });
    await waitFor(() => expect(screen.getByTestId("sidebar-annotation-ann-p2")).toBeInTheDocument(), {
      timeout: 5000,
    });
    const before = annotationGetCalls();
    for (const key of queryKeysForEvent({
      type: "annotation.changed",
      paper_id: "seed-1",
      annotation_id: "ann-p2",
      action: "updated",
    })) {
      void queryClient.invalidateQueries({ queryKey: key });
    }
    await waitFor(() => expect(annotationGetCalls()).toBeGreaterThan(before), { timeout: 5000 });
    expect(queryKeys.annotations.paper("seed-1")).toEqual(["annotations", "paper", "seed-1"]);
  });
});
