/**
 * Adversarial review tests for T43 (Reader core) — see the review report. These try to BREAK the
 * implementation on the sprint-4 focus areas: document change (deep link / flash re-application),
 * the documented `onTextSelection` contract (multi-page selections, selections leaving the pages),
 * out-of-range deep links, HTML-injection through `q`, observer cleanup on unmount, placeholder
 * sizing, overlay geometry at zoom, and the flash lifecycle.
 *
 * `@/lib/pdfjs` is faked (jsdom has no canvas), observers stubbed as in the T43 tests.
 */

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import PdfViewer, { GAP_BASE, type PdfViewerProps } from "@/components/reader/PdfViewer";
import { FLASH_MS } from "@/components/reader/flash";
import { pdfjsFake } from "@/components/reader/pdfjs-fake";
import { installReaderDomStubs } from "@/components/reader/reader-test-utils";
import type { PdfViewerHandle } from "@/components/reader/reader-types";
import { computePageLayout } from "@/components/reader/zoom";
import { readerGeometry } from "@/components/reader/reader-geometry";
import { createRef, type RefObject } from "react";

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

describe("document change (file prop)", () => {
  it("re-applies the deep link when the viewer switches to another PDF", async () => {
    const { rerender } = render(<PdfViewer file="/api/v1/files/a" initialPage={1} />);
    await waitForViewer();
    await waitFor(() => expect(scrollEl().scrollTop).toBe(0));
    rerender(<PdfViewer file="/api/v1/files/b" initialPage={3} />);
    // the new document loaded (data-page-count still 3) — the deep link must scroll to page 3
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
    const layout = expectedLayout();
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(layout.entries.at(2)!.top, 5), {
      timeout: 2000,
    });
  });

  it("does not re-scroll when only initialPage changes (URL-sync navigation must not loop)", async () => {
    const { rerender } = render(<PdfViewer file={FILE} initialPage={1} />);
    await waitForViewer();
    await waitFor(() => expect(scrollEl().scrollTop).toBe(0));
    // The ReaderPage URL sync wires `initialPage` to the URL's `page`, which follows the current
    // page while scrolling: a prop-only change (same document) must NOT re-scroll — otherwise
    // scrolling would loop. The deep link is (re)applied on a document change only (covered by
    // the "switches to another PDF" test above).
    rerender(<PdfViewer file={FILE} initialPage={3} />);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(scrollEl().scrollTop).toBe(0);
  });

  it("re-flashes the passage for the new document after the first flash was consumed", async () => {
    vi.useFakeTimers();
    try {
      pdfjsFake.pages[1] = { width: 612, height: 792, spans: ["Alpha beta gamma delta epsilon zeta."] };
      const { rerender } = render(
        <PdfViewer file="/api/v1/files/a" initialPage={2} passageQuery="alpha beta gamma" />,
      );
      // flush microtasks/timers until the flash marks appear on page 2 of document A
      let marks = 0;
      for (let i = 0; i < 60 && marks === 0; i += 1) {
        await act_tick(100);
        marks = document.querySelectorAll('[data-reader-page="2"] mark.passage-flash').length;
      }
      expect(marks).toBeGreaterThan(0);
      // let the first flash expire and be consumed
      await act_tick(FLASH_MS + 100);
      expect(document.querySelectorAll("mark.passage-flash").length).toBe(0);
      // switch documents: same page, same passage — the new document must flash again
      rerender(<PdfViewer file="/api/v1/files/b" initialPage={2} passageQuery="alpha beta gamma" />);
      let marksB = 0;
      for (let i = 0; i < 60 && marksB === 0; i += 1) {
        await act_tick(100);
        marksB = document.querySelectorAll('[data-reader-page="2"] mark.passage-flash').length;
      }
      expect(marksB).toBeGreaterThan(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

/** Advance fake timers inside act and flush the microtask queue. */
async function act_tick(ms: number): Promise<void> {
  const { act } = await import("@testing-library/react");
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

describe("onTextSelection contract", () => {
  function mockSelection(range: Range, text: string, collapsed = false) {
    (range as unknown as { getClientRects: () => DOMRectList }).getClientRects = () =>
      [] as unknown as DOMRectList;
    const selection = {
      isCollapsed: collapsed,
      rangeCount: collapsed ? 0 : 1,
      toString: () => text,
      getRangeAt: () => range,
    };
    return vi.spyOn(window, "getSelection").mockReturnValue(selection as unknown as Selection);
  }

  it("reports a multi-page selection for the page of the range's start (as documented)", async () => {
    const onTextSelection = vi.fn();
    renderViewer({ onTextSelection });
    await waitForViewer();
    const page1 = document.querySelector('[data-reader-page="1"]') as HTMLElement;
    const page2 = document.querySelector('[data-reader-page="2"]') as HTMLElement;
    const startNode = page1.querySelector(".textLayer span")!.firstChild as Text;
    const endNode = page2.querySelector(".textLayer span")!.firstChild as Text;
    const range = document.createRange();
    range.setStart(startNode, 0);
    range.setEnd(endNode, 5);
    mockSelection(range, "cross-page selection text");
    fireEvent.mouseUp(scrollEl());
    expect(onTextSelection).toHaveBeenCalledWith(expect.objectContaining({ pageNumber: 1 }));
  });

  it("reports null when the selection leaves the pages (e.g. toolbar text)", async () => {
    const onTextSelection = vi.fn();
    renderViewer({ onTextSelection });
    await waitForViewer();
    const node = screen.getByText("/ 3").firstChild as Text;
    const range = document.createRange();
    range.setStart(node, 0);
    range.setEnd(node, 2);
    mockSelection(range, "/ ");
    fireEvent.mouseUp(scrollEl());
    expect(onTextSelection).toHaveBeenLastCalledWith(null);
  });
});

describe("deep links and flash robustness", () => {
  it("clamps an out-of-range ?page= to the last page", async () => {
    renderViewer({ initialPage: 999 });
    await waitForViewer();
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout().entries.at(2)!.top, 5));
  });

  it("scrolls to a far deep-linked page even when it starts outside the render window", async () => {
    pdfjsFake.numPages = 10;
    pdfjsFake.visiblePages = new Set([1]);
    renderViewer({ initialPage: 8 });
    await waitFor(() => expect(screen.getByTestId("page-canvas-1")).toBeInTheDocument());
    await waitFor(() => expect(scrollEl().scrollTop).toBeCloseTo(expectedLayout(10).entries.at(7)!.top, 5));
  });

  it("treats q as plain text — markup in the passage is highlighted, never parsed as HTML", async () => {
    const payload = "<img src=x onerror=window.__pwned=1>";
    pdfjsFake.pages[0] = { width: 612, height: 792, spans: [`Before ${payload} after.`] };
    renderViewer({ initialPage: 1, passageQuery: payload });
    await waitForViewer();
    const page1 = document.querySelector('[data-reader-page="1"]') as HTMLElement;
    await waitFor(() => expect(page1.querySelectorAll("mark.passage-flash").length).toBeGreaterThan(0));
    expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
    expect(page1.querySelector(".textLayer img")).toBeNull();
    const marked = Array.from(page1.querySelectorAll("mark.passage-flash"))
      .map((m) => m.textContent)
      .join("");
    expect(marked).toBe(payload);
  });
});

describe("virtualization", () => {
  it("sizes every placeholder exactly like the page it stands in for", async () => {
    pdfjsFake.numPages = 10;
    pdfjsFake.visiblePages = new Set([5]);
    renderViewer();
    await waitFor(() => expect(screen.getByTestId("page-canvas-5")).toBeInTheDocument());
    const layout = expectedLayout(10);
    for (const n of [1, 2, 8, 9, 10]) {
      const placeholder = screen.getByTestId(`page-placeholder-${n}`);
      const slot = placeholder.parentElement as HTMLElement;
      expect(Number.parseFloat(slot.style.width)).toBeCloseTo(layout.entries.at(n - 1)!.width, 1);
      expect(Number.parseFloat(slot.style.height)).toBeCloseTo(layout.entries.at(n - 1)!.height, 1);
    }
  });

  it("disconnects the IntersectionObserver and unobserves every page on unmount", async () => {
    const observed: Element[] = [];
    const unobserved: Element[] = [];
    let disconnects = 0;
    const Base = window.IntersectionObserver;
    window.IntersectionObserver = class extends Base {
      observe(el: Element): void {
        observed.push(el);
        super.observe(el);
      }
      unobserve(el: Element): void {
        unobserved.push(el);
        super.unobserve(el);
      }
      disconnect(): void {
        disconnects += 1;
        super.disconnect();
      }
    } as unknown as typeof IntersectionObserver;
    try {
      const { unmount } = renderViewer();
      await waitForViewer();
      expect(observed.length).toBe(3);
      unmount();
      expect(disconnects).toBeGreaterThan(0);
      expect(unobserved.length).toBe(observed.length);
    } finally {
      window.IntersectionObserver = Base;
    }
  });
});

describe("extension points", () => {
  it("updates the overlay page geometry when the zoom changes (overlay correct at any zoom)", async () => {
    const seen = new Map<number, string>();
    renderViewer({
      renderPageOverlay: (page) => {
        const text = `${page.pageNumber}:${page.width.toFixed(2)}x${page.height.toFixed(2)}@${page.scale.toFixed(4)}`;
        seen.set(page.pageNumber, text);
        return <div data-testid={`overlay-content-${page.pageNumber}`}>{text}</div>;
      },
    });
    await waitForViewer();
    const layout = expectedLayout();
    expect(seen.get(1)).toBe(
      `1:${layout.entries.at(0)!.width.toFixed(2)}x${layout.entries.at(0)!.height.toFixed(2)}@${layout.scale.toFixed(4)}`,
    );
    await userEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    await waitFor(() =>
      expect(seen.get(1)).toBe(
        `1:${(layout.entries.at(0)!.width * 1.25).toFixed(2)}x${(layout.entries.at(0)!.height * 1.25).toFixed(2)}@${(layout.scale * 1.25).toFixed(4)}`,
      ),
    );
  });

  it("clamps scrollToPage(0) / negative pages to page 1 on the imperative handle", async () => {
    const ref = createRef<PdfViewerHandle>();
    renderViewer({}, ref);
    await waitForViewer();
    const { act } = await import("@testing-library/react");
    act(() => ref.current?.scrollToPage(0));
    expect(scrollEl().scrollTop).toBe(0);
    expect(ref.current?.getCurrentPage()).toBe(1);
  });
});
