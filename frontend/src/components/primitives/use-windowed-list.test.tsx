/**
 * useWindowedList tests: only the rows in view (plus overscan) render, inside any scroll
 * container and below other content; scrolling re-windows; the keyboard moves a roving focus
 * through rows, scrolling them into view; scrollToIndex aligns rows.
 */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { useLayoutEffect } from "react";

import {
  computeRange,
  scrollDeltaForRow,
  useWindowedList,
  type WindowedList,
} from "@/components/primitives/use-windowed-list";

describe("computeRange", () => {
  it("covers the visible rows plus overscan", () => {
    expect(computeRange(0, 300, 1000, 60, 2)).toEqual({ start: 0, end: 6 });
    expect(computeRange(600, 900, 1000, 60, 2)).toEqual({ start: 8, end: 16 });
  });

  it("clamps to the list", () => {
    expect(computeRange(59_700, 60_300, 1000, 60, 3)).toEqual({ start: 992, end: 999 });
  });

  it("renders the first rows while the list is below the viewport", () => {
    expect(computeRange(-900, -600, 1000, 60, 4)).toEqual({ start: 0, end: 3 });
    expect(computeRange(0, 300, 0, 60, 4)).toEqual({ start: 0, end: -1 });
  });
});

describe("scrollDeltaForRow", () => {
  it("scrolls only when needed under auto", () => {
    expect(scrollDeltaForRow(100, 60, 300, 0, "auto")).toBe(0);
    expect(scrollDeltaForRow(280, 60, 300, 0, "auto")).toBe(40);
    expect(scrollDeltaForRow(-30, 60, 300, 0, "auto")).toBe(-30);
  });

  it("keeps rows clear of a sticky header", () => {
    expect(scrollDeltaForRow(30, 60, 300, 52, "auto")).toBe(-22);
    expect(scrollDeltaForRow(500, 60, 300, 52, "start")).toBe(448);
  });

  it("aligns center and end", () => {
    expect(scrollDeltaForRow(600, 60, 300, 0, "center")).toBe(480);
    expect(scrollDeltaForRow(600, 60, 300, 0, "end")).toBe(360);
  });
});

const ROW = 60;
const VIEWPORT = 300;
const HEADER = 120; // content above the list inside the scroller

let api: WindowedList | null = null;

function List({ count }: { count: number }) {
  const list = useWindowedList({ count, rowHeight: ROW, overscan: 2 });
  return (
    <ListView
      list={list}
      onApi={(value) => {
        api = value;
      }}
    />
  );
}

function ListView({ list, onApi }: { list: WindowedList; onApi: (list: WindowedList) => void }) {
  useLayoutEffect(() => {
    onApi(list);
  });
  return (
    <div data-testid="scroller" style={{ overflowY: "auto" }}>
      <div style={{ height: HEADER }}>Above the list</div>
      <div role="list" aria-label="Papers" data-testid="list" {...list.listProps}>
        {list.rows.map(({ index }) => (
          <div role="listitem" key={index} {...list.getRowProps(index)}>
            Paper {index}
          </div>
        ))}
      </div>
    </div>
  );
}

/** jsdom has no layout: the scroller is a 300 px viewport, the list sits 120 px into it. */
function installGeometry(): () => void {
  const original = HTMLElement.prototype.getBoundingClientRect;
  HTMLElement.prototype.getBoundingClientRect = function rect(this: HTMLElement) {
    const scroller = document.querySelector<HTMLElement>("[data-testid='scroller']");
    const top =
      this.dataset.testid === "list" ? HEADER - (scroller?.scrollTop ?? 0) : this.dataset.testid === "scroller" ? 0 : 0;
    return { top, left: 0, width: 600, height: 0, right: 600, bottom: top, x: 0, y: top, toJSON: () => ({}) } as DOMRect;
  };
  const clientHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight");
  Object.defineProperty(HTMLElement.prototype, "clientHeight", {
    configurable: true,
    get(this: HTMLElement) {
      return this.dataset.testid === "scroller" ? VIEWPORT : 0;
    },
  });
  return () => {
    HTMLElement.prototype.getBoundingClientRect = original;
    if (clientHeight !== undefined) Object.defineProperty(HTMLElement.prototype, "clientHeight", clientHeight);
  };
}

function renderedIndexes(): number[] {
  return screen.getAllByRole("listitem").map((row) => Number(row.getAttribute("data-index")));
}

async function scrollTo(top: number): Promise<void> {
  const scroller = screen.getByTestId("scroller");
  scroller.scrollTop = top;
  fireEvent.scroll(scroller);
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
}

describe("useWindowedList", () => {
  let restore: () => void;
  beforeEach(() => {
    restore = installGeometry();
    api = null;
  });
  afterEach(() => restore());

  it("renders only the visible rows plus overscan, in a box of the full height", () => {
    render(<List count={452} />);
    // Viewport 0..300, list starts at 120: rows 0..2 visible (+2 overscan).
    expect(renderedIndexes()).toEqual([0, 1, 2, 3, 4]);
    expect(screen.getByTestId("list")).toHaveStyle({ height: `${452 * ROW}px`, position: "relative" });
    expect(screen.getByText("Paper 3")).toHaveStyle({ position: "absolute", top: "180px", height: "60px" });
  });

  it("re-windows on scroll", async () => {
    render(<List count={452} />);
    await scrollTo(120 + 60 * 100); // row 100 at the top of the viewport
    expect(renderedIndexes()).toEqual([0, 98, 99, 100, 101, 102, 103, 104, 105, 106]);
    // Row 0 stays rendered: it holds the roving tab stop.
    expect(screen.getByText("Paper 0")).toHaveAttribute("tabindex", "0");
  });

  it("moves focus through rows with the keyboard, scrolling them into view", async () => {
    render(<List count={452} />);
    const scroller = screen.getByTestId("scroller");
    screen.getByText("Paper 0").focus();

    fireEvent.keyDown(screen.getByText("Paper 0"), { key: "ArrowDown" });
    expect(screen.getByText("Paper 1")).toHaveFocus();
    expect(screen.getByText("Paper 1")).toHaveAttribute("tabindex", "0");
    expect(screen.getByText("Paper 0")).toHaveAttribute("tabindex", "-1");

    fireEvent.keyDown(screen.getByText("Paper 1"), { key: "End" });
    expect(screen.getByText("Paper 451")).toHaveFocus();
    // Row 451 bottom aligned with the viewport bottom.
    expect(scroller.scrollTop).toBe(HEADER + 452 * ROW - VIEWPORT);

    fireEvent.keyDown(screen.getByText("Paper 451"), { key: "Home" });
    expect(screen.getByText("Paper 0")).toHaveFocus();
    expect(scroller.scrollTop).toBe(HEADER);
  });

  it("ignores keys from controls inside a row", () => {
    render(<List count={10} />);
    const list = screen.getByTestId("list");
    fireEvent.keyDown(list, { key: "ArrowDown" });
    expect(api?.activeIndex).toBe(0);
  });

  it("scrolls a row to the start on request", () => {
    render(<List count={452} />);
    act(() => api?.scrollToIndex(50, { align: "start" }));
    expect(screen.getByTestId("scroller").scrollTop).toBe(HEADER + 50 * ROW);
  });

  it("keeps the focused row valid when the list shrinks", () => {
    const { rerender } = render(<List count={452} />);
    act(() => api?.setActiveIndex(400));
    rerender(<List count={10} />);
    expect(api?.activeIndex).toBe(9);
  });
});
