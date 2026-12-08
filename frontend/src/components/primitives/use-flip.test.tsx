/**
 * FLIP tests: elements start where they were (inverted translate) and glide to 0; unmoved or
 * detached elements and reduced motion are skipped; the DOM helpers pick the right followers.
 */
import { fireEvent, render } from "@testing-library/react";
import { useState } from "react";

import { flipScopeOf, followingElements } from "@/components/primitives/dom";
import { recordAnimations, setRect, stubReducedMotion } from "@/components/primitives/test-geometry";
import { captureRects, playFlip, useFlip } from "@/components/primitives/use-flip";

let recorder: ReturnType<typeof recordAnimations>;
const originalMatchMedia = window.matchMedia;

beforeEach(() => {
  recorder = recordAnimations();
  stubReducedMotion(false);
});

afterEach(() => {
  recorder.restore();
  window.matchMedia = originalMatchMedia;
  document.body.innerHTML = "";
});

function element(top: number): HTMLElement {
  const node = document.createElement("div");
  document.body.append(node);
  setRect(node, { top });
  return node;
}

describe("playFlip", () => {
  it("plays each moved element from its old position back to 0", () => {
    const a = element(100);
    const b = element(200);
    const first = captureRects([a, b]);
    setRect(a, { top: 340 });
    setRect(b, { top: 200 }); // did not move

    const animations = playFlip(first, { duration: 240 });
    expect(animations).toHaveLength(1);
    const [call] = recorder.calls;
    expect(call?.element).toBe(a);
    expect(call?.keyframes).toEqual([{ transform: "translate(0px, -240px)" }, { transform: "translate(0, 0)" }]);
    expect(call?.options).toMatchObject({ duration: 240, easing: "cubic-bezier(0.22, 0.8, 0.24, 1)" });
  });

  it("clamps long moves to maxDistance", () => {
    const a = element(0);
    const first = captureRects([a]);
    setRect(a, { top: 5000 });
    playFlip(first, { maxDistance: 800 });
    expect(recorder.calls[0]?.keyframes[0]).toEqual({ transform: "translate(0px, -800px)" });
  });

  it("skips detached elements", () => {
    const a = element(0);
    const first = captureRects([a]);
    a.remove();
    expect(playFlip(first)).toEqual([]);
  });

  it("does nothing under reduced motion", () => {
    stubReducedMotion(true);
    const a = element(0);
    const first = captureRects([a]);
    setRect(a, { top: 100 });
    expect(playFlip(first)).toEqual([]);
    expect(recorder.calls).toHaveLength(0);
  });

  it("cancels a running FLIP before starting the next one", () => {
    const a = element(0);
    let first = captureRects([a]);
    setRect(a, { top: 100 });
    const [running] = playFlip(first);
    const cancelled = vi.fn();
    running?.addEventListener("cancel", cancelled);

    first = captureRects([a]);
    setRect(a, { top: 0 });
    playFlip(first);
    expect(cancelled).toHaveBeenCalledTimes(1);
    expect(recorder.calls).toHaveLength(2);
  });
});

describe("useFlip", () => {
  function Stack() {
    const [open, setOpen] = useState(false);
    const flip = useFlip({ duration: 180 });
    return (
      <div>
        <button
          type="button"
          onClick={() => {
            const follower = document.getElementById("follower");
            if (follower !== null) flip.capture([follower]);
            setOpen(true);
            // jsdom has no layout: move the follower as the browser would.
            if (follower !== null) setRect(follower, { top: 300 });
          }}
        >
          open
        </button>
        {open && <div>panel</div>}
        <div id="follower" />
      </div>
    );
  }

  it("plays the captured elements after the re-render", () => {
    const { getByRole } = render(<Stack />);
    setRect(document.getElementById("follower")!, { top: 100 });
    fireEvent.click(getByRole("button"));
    expect(recorder.calls).toHaveLength(1);
    expect(recorder.calls[0]?.keyframes[0]).toEqual({ transform: "translate(0px, -200px)" });
    expect(recorder.calls[0]?.options.duration).toBe(180);
  });
});

describe("followingElements", () => {
  it("collects later siblings up to the scope, never body-level portals", () => {
    document.body.innerHTML = `
      <div id="root"><main id="scope" data-flip-scope>
        <section id="g1"><div id="r1"></div><div id="r2"></div><div id="r3"></div></section>
        <section id="g2"></section>
      </main><footer id="after-scope"></footer></div>
      <div id="portal"></div>`;
    const r2 = document.getElementById("r2")!;
    const scope = flipScopeOf(r2);
    expect(scope?.id).toBe("scope");
    expect(followingElements(r2, scope).map((node) => node.id)).toEqual(["r3", "g2"]);
    expect(followingElements(r2, null).map((node) => node.id)).toEqual(["r3", "g2", "after-scope"]);
  });
});
