/**
 * Edge cases of the reader's annotation wiring (`reader-annotations.tsx` + `ReaderPage.tsx`):
 *
 * - the selection popover is anchored to the selection's client rect; when the reader scrolls
 *   or zooms while it is open, the anchor moves with the page, so the fixed-position popover
 *   must close (it must not stay open at a stale position over unrelated content);
 * - `?annotation=<unknown id>` must be a harmless one-shot (no crash, nothing selected, no
 *   scroll);
 * - `?annotation=<id of an annotation on another PDF>` selects it in the sidebar but must not
 *   scroll (there is nothing to scroll to in the current PDF).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";

import * as authApi from "@/api/auth-api";
import { createAppRouter } from "@/router";
import {
  ARTIFACT_CURRENT,
  ARTIFACT_OTHER,
  installAnnotationsApi,
  makeAnnotation,
} from "@/components/annotations/annotations-test-utils";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import {
  installDomStubs,
  installFakeBackend,
  makeDetail,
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
const A_OTHER_PDF = makeAnnotation({
  id: "ann-old",
  artifact_id: ARTIFACT_OTHER,
  page: 2,
  quote: "On a replaced PDF.",
});

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const router = createAppRouter(queryClient, createMemoryHistory({ initialEntries: [path] }));
  const utils = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { router, queryClient, ...utils };
}

/** Select the text of `page`'s text layer span (jsdom has no layout; give the range geometry). */
function selectPageText(page: number): void {
  const span = document.querySelector(`[data-reader-page="${page}"] .textLayer span`);
  if (span == null) throw new Error("page span not rendered");
  const range = document.createRange();
  range.setStart(span.firstChild ?? span, 0);
  range.setEnd(span.firstChild ?? span, span.textContent?.length ?? 0);
  range.getClientRects = () => [new DOMRect(100, 200, 300, 20)] as unknown as DOMRectList;
  const pageElement = document.querySelector(`[data-reader-page="${page}"]`) as HTMLElement;
  pageElement.getBoundingClientRect = () => new DOMRect(0, 0, 612, 792);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

async function openPopover(): Promise<void> {
  selectPageText(1);
  fireEvent.mouseUp(screen.getByTestId("reader-scroll"));
  await screen.findByTestId("annotation-popover", undefined, { timeout: 5000 });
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
  installAnnotationsApi({ annotations: [A_PAGE1, A_OTHER_PDF], currentArtifactId: ARTIFACT_CURRENT });
});

describe("reader annotations: popover vs scroll/zoom, deep-link edges", () => {
  it("closes the selection popover when the reader scrolls while it is open", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    // The annotations are drawn (the list itself is one click away below 1100 px).
    await waitFor(() => expect(screen.getByTestId("annotation-rect-ann-p1-0")).toBeInTheDocument(), { timeout: 5000 });
    await openPopover();
    fireEvent.scroll(screen.getByTestId("reader-scroll"));
    await waitFor(() => expect(screen.queryByTestId("annotation-popover")).not.toBeInTheDocument(), { timeout: 3000 });
  });

  it("closes the selection popover when zooming while it is open", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    // The annotations are drawn (the list itself is one click away below 1100 px).
    await waitFor(() => expect(screen.getByTestId("annotation-rect-ann-p1-0")).toBeInTheDocument(), { timeout: 5000 });
    await openPopover();
    fireEvent.click(screen.getByLabelText("Zoom in"));
    await waitFor(() => expect(screen.queryByTestId("annotation-popover")).not.toBeInTheDocument(), { timeout: 3000 });
  });

  it("treats an unknown ?annotation=<id> as a harmless one-shot (no selection, no scroll, no crash)", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read?annotation=does-not-exist");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    fireEvent.click(await screen.findByTestId("annotations-toggle", undefined, { timeout: 5000 }));
    const sidebar = await screen.findByTestId("annotation-sidebar", undefined, { timeout: 5000 });
    expect(sidebar).toHaveTextContent("Page one highlight.");
    // Nothing selected, no scroll happened.
    expect(screen.queryByTestId("sidebar-annotation-ann-p1")?.getAttribute("data-selected")).not.toBe("true");
    expect(screen.getByTestId("reader-scroll").scrollTop).toBe(0);
  });

  it("selects an ?annotation=<id> on another PDF in the list (opened on it) without scrolling", { timeout: 20000 }, async () => {
    renderAt("/papers/seed-1/read?annotation=ann-old");
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument(), { timeout: 5000 });
    const item = await screen.findByTestId("sidebar-annotation-ann-old", undefined, { timeout: 5000 });
    await waitFor(() => expect(item).toHaveAttribute("data-selected", "true"), { timeout: 5000 });
    // On another PDF: selected, but the reader does not scroll.
    expect(screen.getByTestId("reader-scroll").scrollTop).toBe(0);
    // And it is not drawn in the overlay.
    expect(document.querySelector('[data-testid="annotation-rect-ann-old-0"]')).toBeNull();
  });
});
