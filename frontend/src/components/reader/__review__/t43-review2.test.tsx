/**
 * Adversarial review tests for T43 (second review pass) — gaps not covered by the implementer's
 * tests or the first review pass:
 *
 * - virtualization dynamics: a page entering the ±2 window gets its canvas, a page leaving it
 *   releases the canvas (placeholder instead), with a manually fired IntersectionObserver;
 * - the deep-link flash must stay bound to the deep-linked page: when `initialPage` changes while
 *   `q` is still present (exactly what the ReaderPage URL sync does when the user scrolls), the
 *   flash must not move to the new page nor leave stale `<mark>`s on the old one;
 * - zoom anchoring keeps the current-page indicator (not just scrollTop).
 *
 * `@/lib/pdfjs` is faked as in the T43 tests; the IntersectionObserver is replaced with a
 * controllable stub so visibility changes can be fired explicitly.
 */

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import PdfViewer, { GAP_BASE, type PdfViewerProps } from "@/components/reader/PdfViewer";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import { computePageLayout, zoomAnchoredScrollTop } from "@/components/reader/zoom";
import { readerGeometry } from "@/components/reader/reader-geometry";

vi.mock("@/lib/pdfjs", async () => await import("@/components/reader/pdfjs-fake"));

beforeAll(() => {
  installReaderDomStubs();
});

interface IOEntry {
  target: Element;
  isIntersecting: boolean;
  contentRect: { width: number; height: number };
}

/** An IntersectionObserver stub whose callbacks the test fires by hand. */
class ControllableIO {
  static instances: ControllableIO[] = [];
  private readonly callback: (entries: IOEntry[], observer: unknown) => void;
  readonly observed = new Set<Element>();
  disconnected = false;

  constructor(callback: (entries: IOEntry[], observer: unknown) => void) {
    this.callback = callback;
    ControllableIO.instances.push(this);
  }

  observe(element: Element): void {
    this.observed.add(element);
  }

  unobserve(element: Element): void {
    this.observed.delete(element);
  }

  disconnect(): void {
    this.disconnected = true;
    this.observed.clear();
  }

  takeRecords(): IOEntry[] {
    return [];
  }

  fire(element: Element, isIntersecting: boolean): void {
    this.callback([{ target: element, isIntersecting, contentRect: { width: 0, height: 0 } }], this);
  }
}

beforeEach(() => {
  vi.clearAllMocks();
  pdfjsFake.reset();
  ControllableIO.instances = [];
  window.IntersectionObserver = ControllableIO as unknown as typeof IntersectionObserver;
});

const FILE = "/api/v1/files/artifact-1";

function renderViewer(props: Partial<PdfViewerProps> = {}) {
  return render(<PdfViewer file={FILE} {...props} />);
}

function scrollEl(): HTMLElement {
  return screen.getByTestId("reader-scroll");
}

async function waitForViewer(): Promise<void> {
  await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
}

function expectedLayout(numPages = pdfjsFake.numPages) {
  const sizes = Array.from({ length: numPages }, () => ({ width: 612, height: 792 }));
  const scale = readerGeometry(pdfjsFake.containerWidth, sizes).fit;
  const gap = GAP_BASE * scale;
  return { scale, gap, ...computePageLayout(sizes, scale, gap) };
}

function pageEl(n: number): HTMLElement {
  return document.querySelector(`[data-reader-page="${n}"]`) as HTMLElement;
}

function io(): ControllableIO {
  const instance = ControllableIO.instances.at(-1);
  expect(instance).toBeDefined();
  return instance!;
}

describe("virtualization dynamics (pages entering/leaving the ±2 window)", () => {
  it("renders a page when it enters the window and releases its canvas when it leaves", async () => {
    pdfjsFake.numPages = 10;
    renderViewer();
    await waitForViewer();
    // before any observer callback: the current page (1) anchors the window → pages 1..3 rendered
    expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument();
    expect(screen.queryByTestId("page-canvas-5")).not.toBeInTheDocument();

    // page 5 becomes visible → the window moves to 3..7
    act(() => io().fire(pageEl(5), true));
    await waitFor(() => expect(screen.getByTestId("page-canvas-5")).toBeInTheDocument());
    for (const n of [3, 4, 6, 7]) expect(screen.getByTestId(`page-canvas-${n}`)).toBeInTheDocument();
    for (const n of [1, 2, 8, 9, 10]) {
      expect(screen.queryByTestId(`page-canvas-${n}`)).not.toBeInTheDocument();
      expect(screen.getByTestId(`page-placeholder-${n}`)).toBeInTheDocument();
    }

    // page 5 leaves again → back to the current-page anchor (still page 1) → pages 1..3
    act(() => io().fire(pageEl(5), false));
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
    expect(screen.queryByTestId("page-canvas-5")).not.toBeInTheDocument();
    expect(screen.getByTestId("page-placeholder-5")).toBeInTheDocument();

    // two visible anchors expand the window on both sides: 1 and 9 visible → 1..3 and 7..10
    act(() => {
      io().fire(pageEl(1), true);
      io().fire(pageEl(9), true);
    });
    await waitFor(() => expect(screen.getByTestId("page-canvas-9")).toBeInTheDocument());
    expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument();
    expect(screen.queryByTestId("page-canvas-5")).not.toBeInTheDocument();
    expect(screen.getByTestId("page-placeholder-5")).toBeInTheDocument();
    expect(screen.getByTestId("page-canvas-10")).toBeInTheDocument();
  });

  it("follows the current page when every observed page left the viewport", async () => {
    pdfjsFake.numPages = 10;
    renderViewer();
    await waitForViewer();
    const layout = expectedLayout(10);
    // scroll to page 9 without any observer callback (fast scroll): the current page anchors
    act(() => {
      scrollEl().scrollTop = layout.entries.at(8)!.top + 5;
      fireEvent.scroll(scrollEl());
    });
    await waitFor(() => expect(screen.getByTestId("page-canvas-9")).toBeInTheDocument());
    expect(screen.queryByTestId("page-canvas-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("page-placeholder-1")).toBeInTheDocument();
  });
});

describe("deep-link flash stays on the deep-linked page", () => {
  it("does not move the flash (or leave stale marks) when initialPage changes while q is present", async () => {
    pdfjsFake.pages[1] = { width: 612, height: 792, spans: ["Alpha beta gamma delta epsilon."] };
    const { rerender } = render(
      <PdfViewer file={FILE} initialPage={2} passageQuery="alpha beta gamma" />,
    );
    await waitForViewer();
    await waitFor(() =>
      expect(document.querySelectorAll('[data-reader-page="2"] mark.passage-flash').length).toBeGreaterThan(0),
    );
    // the ReaderPage URL sync does exactly this when the user scrolls while q is in the URL:
    // `page` changes, `q` is preserved.
    rerender(<PdfViewer file={FILE} initialPage={3} passageQuery="alpha beta gamma" />);
    // the flash must NOT move to page 3 (the passage is not there → no edge flash on page 3)
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(pageEl(3)).not.toHaveClass("page-flash");
    expect(pageEl(3).querySelectorAll("mark.passage-flash")).toHaveLength(0);
    // and the marks on the deep-linked page 2 must not be left behind when the flash is withdrawn
    expect(document.querySelectorAll('[data-reader-page="2"] mark.passage-flash')).toHaveLength(0);
  });
});

describe("zoom anchoring (component level)", () => {
  it("keeps the current page indicator on the anchored page after zooming", async () => {
    const onPageChange = vi.fn();
    renderViewer({ onPageChange });
    await waitForViewer();
    const layout = expectedLayout();
    const scrollTop = layout.entries.at(1)!.top + 100; // 100px into page 2
    act(() => {
      scrollEl().scrollTop = scrollTop;
      fireEvent.scroll(scrollEl());
    });
    await waitFor(() => expect(onPageChange).toHaveBeenLastCalledWith(2));
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() =>
      expect(scrollEl().scrollTop).toBeCloseTo(
        zoomAnchoredScrollTop(scrollTop, layout.entries, layout.totalHeight, 1.25, 0),
        4,
      ),
    );
    // still on page 2: the indicator and the callback agree
    expect(screen.getByTestId("page-jump-input")).toHaveValue("2");
    expect(onPageChange).toHaveBeenLastCalledWith(2);
  });
});
