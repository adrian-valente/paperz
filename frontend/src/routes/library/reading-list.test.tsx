/**
 * The reading list under live updates (slide 12, "nothing below moves"): a paper that arrives
 * in view makes the rows below it glide from where they were (FLIP, transform only) instead of
 * jumping a row down, and the new row fades in; an in-place update moves nothing; a paper that
 * arrives above the view (common in the sorted orders, S1) moves nothing on screen: the scroll
 * position follows it.
 */

import { act, render, screen, waitFor } from "@testing-library/react";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { makeListItem } from "@/components/papers/test-mocks";
import type { PaperListItem } from "@/components/papers/use-papers";
import {
  recordAnimations,
  setRect,
  stubReducedMotion,
  type RecordedAnimation,
} from "@/components/primitives/test-geometry";
import { ReadingList } from "@/routes/library/reading-list";
import { rowTitleId } from "@/routes/library/reading-row-model";

const NOW = new Date("2026-12-08T10:00:00Z");
const originalMatchMedia = window.matchMedia;

let setItems: (items: PaperListItem[]) => void = () => {};

function Harness({
  initial,
  groupByDay,
  expose,
}: {
  initial: PaperListItem[];
  groupByDay: boolean;
  expose: (set: (items: PaperListItem[]) => void) => void;
}) {
  const [items, set] = useState(initial);
  useEffect(() => expose(set), [expose, set]);
  return (
    <ReadingList
      items={items}
      label="Papers"
      backLabel="All papers"
      groupByDay={groupByDay}
      hasNextPage={false}
      isFetchingNextPage={false}
      fetchNextPage={() => {}}
      renderRow={(item) => <span id={rowTitleId(item.id)}>{item.title}</span>}
      now={NOW}
    />
  );
}

async function renderList(initial: PaperListItem[], groupByDay = false): Promise<void> {
  const expose = (set: (items: PaperListItem[]) => void) => {
    setItems = set;
  };
  const rootRoute = createRootRoute({
    component: () => <Harness initial={initial} groupByDay={groupByDay} expose={expose} />,
  });
  const router = createRouter({ routeTree: rootRoute, history: createMemoryHistory({ initialEntries: ["/library"] }) });
  render(<RouterProvider router={router} />);
  await screen.findByRole("list", { name: "Papers" });
}

const row = (title: string): HTMLElement => screen.getByRole("listitem", { name: title });
const callsOn = (calls: RecordedAnimation[], element: Element) => calls.filter((call) => call.element === element);

const paper = (title: string, hoursAgo: number): PaperListItem =>
  makeListItem({ title, created_at: new Date(NOW.getTime() - hoursAgo * 3_600_000).toISOString() });

let animations: ReturnType<typeof recordAnimations>;

beforeEach(() => {
  stubReducedMotion(false);
  animations = recordAnimations();
});

afterEach(() => {
  animations.restore();
  window.matchMedia = originalMatchMedia;
});

describe("ReadingList live arrivals", () => {
  it("glides the rows below a newly arrived paper down from where they were, and fades it in", async () => {
    const older = paper("Older paper", 3);
    const oldest = paper("Oldest paper", 5);
    await renderList([older, oldest], true);
    expect(animations.calls).toHaveLength(0);

    const arrived = paper("Arrived paper", 1);
    act(() => setItems([arrived, older, oldest]));

    // The row that stayed rendered glides from one row up (jsdom renders a short window).
    const [glide] = callsOn(animations.calls, row("Older paper"));
    expect(glide?.keyframes).toEqual([{ transform: "translate(0px, -60px)" }, { transform: "translate(0, 0)" }]);
    const moves = animations.calls.filter((call) => call.keyframes.some((frame) => "transform" in frame));
    expect(moves.every((call) => call.keyframes[0]?.transform === "translate(0px, -60px)")).toBe(true);
    const [fade] = callsOn(animations.calls, row("Arrived paper"));
    expect(fade?.keyframes).toEqual([{ opacity: 0 }, { opacity: 1 }]);
    // The Today heading kept its place: nothing to animate.
    expect(callsOn(animations.calls, screen.getByRole("heading", { name: "Today" }).closest("[role='listitem']")!)).toHaveLength(0);
  });

  it("moves nothing when a row changes in place", async () => {
    const first = paper("First paper", 1);
    const second = paper("Second paper", 2);
    await renderList([first, second]);
    act(() => setItems([{ ...first, status: "analyzing" }, second]));
    expect(animations.calls).toHaveLength(0);
  });

  it("does not glide under reduced motion", async () => {
    stubReducedMotion(true);
    const older = paper("Older paper", 3);
    await renderList([older]);
    act(() => setItems([paper("Arrived paper", 1), older]));
    expect(animations.calls).toHaveLength(0);
  });

  describe("in a list scrolled 600 px down (row 10 at the top of the window)", () => {
    const papers = Array.from({ length: 30 }, (_, index) =>
      makeListItem({ id: `p${index}`, title: `Paper ${String(index).padStart(2, "0")}` }),
    );
    const originalScrollTo = window.scrollTo;
    let scrollTo: ReturnType<typeof vi.fn>;
    const transforms = () => animations.calls.filter((call) => call.keyframes.some((frame) => "transform" in frame));

    beforeEach(async () => {
      scrollTo = vi.fn();
      window.scrollTo = scrollTo as unknown as typeof window.scrollTo;
      await renderList(papers);
      setRect(screen.getByRole("list", { name: "Papers" }), { top: -600 });
      act(() => {
        window.dispatchEvent(new Event("scroll"));
      });
      await waitFor(() => expect(row("Paper 25")).toBeInTheDocument());
      scrollTo.mockClear(); // the router's own scroll restoration on load
    });

    afterEach(() => {
      window.scrollTo = originalScrollTo;
    });

    it("keeps the rows on screen in place when a paper arrives above the view", () => {
      act(() => setItems([makeListItem({ id: "new", title: "Arrived paper" }), ...papers]));
      expect(scrollTo).toHaveBeenCalledWith({ top: 60, behavior: "instant" });
      expect(transforms()).toHaveLength(0);
    });

    it("keeps them in place when a paper above the view leaves", () => {
      act(() => setItems(papers.filter((paper) => paper.id !== "p2")));
      expect(scrollTo).toHaveBeenCalledWith({ top: -60, behavior: "instant" });
      expect(transforms()).toHaveLength(0);
    });

    it("lets a paper that arrives in view glide in, in its sorted place", () => {
      act(() => setItems([...papers.slice(0, 12), makeListItem({ id: "new", title: "Arrived paper" }), ...papers.slice(12)]));
      expect(scrollTo).not.toHaveBeenCalled();
      const [glide] = callsOn(animations.calls, row("Paper 12"));
      expect(glide?.keyframes[0]).toEqual({ transform: "translate(0px, -60px)" });
      expect(callsOn(animations.calls, row("Paper 11"))).toHaveLength(0);
    });
  });
});
