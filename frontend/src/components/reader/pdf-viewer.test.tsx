/**
 * Viewer component tests (planning T43): `PdfViewer` with `@/lib/pdfjs` faked (`pdfjs-fake.tsx`,
 * jsdom has no canvas) — page rendering with text layer, ±2 virtualization via the
 * IntersectionObserver stub, deep-link scroll and passage flash (found / not found → page edge),
 * zoom anchoring, keyboard zoom, page jump, outline panel and navigation, the current-page
 * callback, and the T47 extension points (per-page overlay slot, selection callback, sidebar
 * slot, imperative `scrollToPage` handle). The load-error state shows the error and a download
 * link. Real rendering is covered by the Playwright E2E suite.
 */

import { createRef, type RefObject } from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import PdfViewer, { GAP_BASE, type PdfViewerProps } from "@/components/reader/PdfViewer";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import type { PdfViewerHandle } from "@/components/reader/reader-types";
import { computePageLayout, fitScale, zoomAnchoredScrollTop } from "@/components/reader/zoom";

vi.mock("@/lib/pdfjs", async () => await import("@/components/reader/pdfjs-fake"));

beforeAll(() => {
  installReaderDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  pdfjsFake.reset();
});

const FILE = "/api/v1/files/artifact-1";

function renderViewer(props: Partial<PdfViewerProps> = {}, ref?: RefObject<PdfViewerHandle | null>) {
  return render(<PdfViewer ref={ref} file={FILE} {...props} />);
}

/** The scroll container of the viewer. */
function scrollEl(): HTMLElement {
  return screen.getByTestId("reader-scroll");
}

/** Wait until the document is loaded and the pages are laid out. */
async function waitForViewer(): Promise<void> {
  await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
}

/** The expected layout of the fake document (default: `numPages` pages of 612x792). */
function expectedLayout(numPages = pdfjsFake.numPages) {
  const sizes = Array.from({ length: numPages }, () => ({ width: 612, height: 792 }));
  const scale = fitScale(pdfjsFake.containerWidth, sizes);
  const gap = GAP_BASE * scale;
  return { scale, gap, ...computePageLayout(sizes, scale, gap) };
}

/** Scroll the container to `scrollTop` and fire the scroll event. */
function scrollTo(scrollTop: number): void {
  const el = scrollEl();
  el.scrollTop = scrollTop;
  fireEvent.scroll(el);
}

describe("rendering", () => {
  it("renders every page with canvas and text layer, and sets data-page-count", async () => {
    renderViewer();
    await waitForViewer();
    const viewer = screen.getByTestId("pdf-viewer");
    expect(viewer).toHaveAttribute("data-page-count", "3");
    for (const n of [1, 2, 3]) {
      expect(screen.getByTestId(`page-canvas-${n}`)).toBeInTheDocument();
    }
    // no overlay slot was passed, so no overlay containers
    expect(screen.queryByTestId("page-overlay-1")).not.toBeInTheDocument();
    expect(screen.getByText("Text of page 1.")).toBeInTheDocument();
    expect(document.querySelectorAll(".textLayer").length).toBe(3);
    expect(screen.getByText("page 1 of 3")).toBeInTheDocument();
  });

  it("virtualizes: only pages within ±2 of the visible pages are rendered", async () => {
    pdfjsFake.numPages = 10;
    pdfjsFake.visiblePages = new Set([5]);
    renderViewer();
    await waitFor(() => expect(screen.getByTestId("page-canvas-5")).toBeInTheDocument());
    await waitFor(() => expect(screen.queryByTestId("page-canvas-1")).not.toBeInTheDocument());
    for (const n of [3, 4, 5, 6, 7]) expect(screen.getByTestId(`page-canvas-${n}`)).toBeInTheDocument();
    for (const n of [1, 2, 8, 9, 10]) {
      expect(screen.queryByTestId(`page-canvas-${n}`)).not.toBeInTheDocument();
      expect(screen.getByTestId(`page-placeholder-${n}`)).toBeInTheDocument();
    }
  });

  it("shows the error and a download link when the PDF fails to load", async () => {
    pdfjsFake.failLoad = true;
    renderViewer();
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the PDF.");
    const download = screen.getByRole("link", { name: /Download the PDF/ });
    expect(download).toHaveAttribute("href", FILE);
  });
});

describe("deep links", () => {
  it("scrolls to ?page=N once the page sizes are known", async () => {
    renderViewer({ initialPage: 3 });
    await waitForViewer();
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5));
  });

  it("flashes the passage of ?q= on that page", async () => {
    pdfjsFake.pages[1] = {
      width: 612,
      height: 792,
      spans: ["We propose a new simple network architecture, the Transformer, based", "solely on attention mechanisms."],
    };
    renderViewer({ initialPage: 2, passageQuery: "the transformer, based solely on attention" });
    await waitForViewer();
    const page2 = document.querySelector('[data-reader-page="2"]') as HTMLElement;
    await waitFor(() => expect(page2.querySelectorAll("mark.passage-flash").length).toBeGreaterThan(0));
    // the passage spans the line break between the two spans: one mark per covered text node
    const marks = Array.from(page2.querySelectorAll("mark.passage-flash")).map((mark) => mark.textContent);
    expect(marks).toEqual(["the Transformer, based", "solely on attention"]);
  });

  it("flashes the page edge when the passage is not found", async () => {
    renderViewer({ initialPage: 2, passageQuery: "definitely not on this page" });
    await waitForViewer();
    const page2 = document.querySelector('[data-reader-page="2"]') as HTMLElement;
    await waitFor(() => expect(page2).toHaveClass("page-flash"));
    expect(page2.querySelectorAll("mark.passage-flash")).toHaveLength(0);
  });

  it("clamps an out-of-range flash page to the last page (?page=999&q=…)", async () => {
    renderViewer({ initialPage: 999, passageQuery: "definitely not on this page" });
    await waitForViewer();
    // the scroll is clamped to the last page and the flash edge-flashes THERE, not nowhere
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5));
    const page3 = document.querySelector('[data-reader-page="3"]') as HTMLElement;
    await waitFor(() => expect(page3).toHaveClass("page-flash"));
    expect(page3.querySelectorAll("mark.passage-flash")).toHaveLength(0);
    expect(document.querySelector('[data-reader-page="1"]')).not.toHaveClass("page-flash");
  });
});

describe("zoom and scroll", () => {
  it("zoom in keeps the current page and the offset within it anchored", async () => {
    renderViewer();
    await waitForViewer();
    const layout = expectedLayout();
    const scrollTop = layout.entries.at(1)!.top + 100; // 100px into page 2
    scrollTo(scrollTop);
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    const factor = 1.25;
    const expected = zoomAnchoredScrollTop(scrollTop, layout.entries, layout.totalHeight, factor, 0);
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expected, 4));
    expect(screen.getByTitle("Fit width")).toHaveTextContent("125%");
  });

  it("zooms out with the keyboard '-' and back in with '+'", async () => {
    renderViewer();
    await waitForViewer();
    fireEvent.keyDown(window, { key: "-" });
    expect(await screen.findByTitle("Fit width")).toHaveTextContent("80%");
    fireEvent.keyDown(window, { key: "+" });
    expect(await screen.findByTitle("Fit width")).toHaveTextContent("100%");
  });

  it("does not zoom from a text field", async () => {
    renderViewer();
    await waitForViewer();
    fireEvent.keyDown(screen.getByTestId("page-jump-input"), { key: "+" });
    expect(screen.getByTitle("Fit width")).toHaveTextContent("100%");
  });

  it("jump input scrolls to the entered page", async () => {
    renderViewer();
    await waitForViewer();
    const input = screen.getByTestId("page-jump-input");
    await userEvent.clear(input);
    await userEvent.type(input, "3{Enter}");
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5));
  });

  it("reports the current page on scroll", async () => {
    const onPageChange = vi.fn();
    renderViewer({ onPageChange });
    await waitForViewer();
    scrollTo(expectedLayout().entries.at(1)!.top + 10);
    await waitFor(() => expect(onPageChange).toHaveBeenCalledWith(2));
  });

  it("exposes scrollToPage / getCurrentPage on the imperative handle", async () => {
    const ref = createRef<PdfViewerHandle>();
    renderViewer({}, ref);
    await waitForViewer();
    act(() => ref.current?.scrollToPage(3));
    expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5);
    expect(ref.current?.getCurrentPage()).toBe(3);
    act(() => ref.current?.scrollToPage(2, 0.5));
    expect(scrollEl().scrollTop).toBeCloseTo(
      expectedLayout().entries.at(1)!.top + 0.5 * expectedLayout().entries.at(1)!.height,
      4,
    );
  });

  it("lands scrollToPage(p, 0) exactly on the page top and switches the indicator at the boundary", async () => {
    const onPageChange = vi.fn();
    const ref = createRef<PdfViewerHandle>();
    renderViewer({ onPageChange }, ref);
    await waitForViewer();
    const layout = expectedLayout();
    // page tops are scroll offsets exactly (no wrapper padding): scrollToPage(2, 0) is exact
    act(() => ref.current?.scrollToPage(2, 0));
    expect(scrollEl().scrollTop).toBeCloseTo(layout.entries.at(1)!.top, 5);
    expect(ref.current?.getCurrentPage()).toBe(2);
    // one pixel before the page top the indicator still shows page 1
    onPageChange.mockClear();
    scrollTo(layout.entries.at(1)!.top - 1);
    expect(ref.current?.getCurrentPage()).toBe(1);
    expect(onPageChange).not.toHaveBeenCalledWith(2);
    // at the page top it switches
    scrollTo(layout.entries.at(1)!.top);
    expect(ref.current?.getCurrentPage()).toBe(2);
  });
});

describe("outline", () => {
  it("shows the outline in a collapsible panel and navigates on click", async () => {
    pdfjsFake.outline = [
      { title: "Chapter 1", dest: "ch1", items: [{ title: "Section 1.1", dest: "s11" }] },
      { title: "Chapter 2", dest: "ch2" },
    ];
    pdfjsFake.destinations = { ch1: 2, s11: 3, ch2: 1 };
    renderViewer();
    await waitForViewer();
    expect(screen.queryByTestId("outline-panel")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("outline-toggle"));
    const panel = await screen.findByTestId("outline-panel");
    expect(panel).toHaveTextContent("Chapter 1");
    expect(panel).toHaveTextContent("Section 1.1");
    await userEvent.click(screen.getByRole("button", { name: "Section 1.1" }));
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5));
    await userEvent.click(screen.getByTestId("outline-toggle"));
    expect(screen.queryByTestId("outline-panel")).not.toBeInTheDocument();
  });

  it("hides the outline toggle when the document has no outline", async () => {
    pdfjsFake.outline = null;
    renderViewer();
    await waitForViewer();
    expect(screen.queryByTestId("outline-toggle")).not.toBeInTheDocument();
  });
});

describe("extension points for T47", () => {
  it("renders the per-page overlay slot above the text layer with the page geometry", async () => {
    const layout = expectedLayout();
    renderViewer({
      renderPageOverlay: (page) => (
        <div data-testid={`overlay-content-${page.pageNumber}`}>
          {`${page.pageNumber}:${Math.round(page.width)}x${Math.round(page.height)}@${page.scale.toFixed(3)}`}
        </div>
      ),
    });
    await waitForViewer();
    const overlay = screen.getByTestId("page-overlay-1");
    const content = screen.getByTestId("overlay-content-1");
    expect(overlay.contains(content)).toBe(true);
    expect(content).toHaveTextContent(
      `1:${Math.round(layout.entries.at(0)!.width)}x${Math.round(layout.entries.at(0)!.height)}@${layout.scale.toFixed(3)}`,
    );
  });

  it("fires onTextSelection with the page, text, rects and page rect on mouseup in a page", async () => {
    const onTextSelection = vi.fn();
    renderViewer({ onTextSelection });
    await waitForViewer();
    const page1 = document.querySelector('[data-reader-page="1"]') as HTMLElement;
    const textNode = page1.querySelector(".textLayer span")!.firstChild as Text;
    const range = document.createRange();
    range.setStart(textNode, 0);
    range.setEnd(textNode, 9); // "Text of p"
    // jsdom's Range has no layout, hence no getClientRects; stub it with an empty list.
    (range as unknown as { getClientRects: () => DOMRectList }).getClientRects = () =>
      [] as unknown as DOMRectList;
    const selection = {
      isCollapsed: false,
      rangeCount: 1,
      toString: () => "Text of p",
      getRangeAt: () => range,
    };
    const spy = vi.spyOn(window, "getSelection").mockReturnValue(selection as unknown as Selection);
    fireEvent.mouseUp(scrollEl());
    expect(onTextSelection).toHaveBeenCalledWith(
      expect.objectContaining({ pageNumber: 1, text: "Text of p" }),
    );
    const call = onTextSelection.mock.calls[0]?.[0];
    expect(Array.isArray(call.clientRects)).toBe(true);
    expect(call.pageRect).toBeDefined();
    // a collapsed selection reports null
    spy.mockReturnValue({ isCollapsed: true, rangeCount: 0, toString: () => "", getRangeAt: () => range } as unknown as Selection);
    fireEvent.mouseUp(scrollEl());
    expect(onTextSelection).toHaveBeenLastCalledWith(null);
    spy.mockRestore();
  });

  it("renders the sidebar slot in the right-side panel", async () => {
    renderViewer({ sidebar: <div data-testid="annotation-sidebar">annotations here</div> });
    await waitForViewer();
    expect(screen.getByTestId("reader-sidebar")).toHaveTextContent("annotations here");
  });
});
