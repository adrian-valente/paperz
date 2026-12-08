/**
 * The reading list under live updates (slide 12, "nothing below moves"): a paper that arrives
 * above the rows on screen makes them glide from where they were (FLIP, transform only) instead
 * of jumping a row down, and the new row fades in; an in-place update moves nothing.
 */

import { act, render, screen } from "@testing-library/react";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { makeListItem } from "@/components/papers/test-mocks";
import type { PaperListItem } from "@/components/papers/use-papers";
import { recordAnimations, stubReducedMotion, type RecordedAnimation } from "@/components/primitives/test-geometry";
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
});
