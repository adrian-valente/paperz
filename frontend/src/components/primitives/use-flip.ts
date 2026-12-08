/**
 * FLIP (First, Last, Invert, Play): animate a layout change with `transform` only.
 *
 *   const flip = useFlip();
 *   const toggle = () => {
 *     flip.capture(followingElements(row, flipScopeOf(row))); // First: before the DOM changes
 *     setOpen((value) => !value);                              // the change itself
 *   };
 *   // Last + Invert + Play happen in the hook's layout effect after the re-render, before paint:
 *   // each captured element starts where it was (translate by the difference) and glides to 0.
 *
 * Call `flip.play()` yourself (in a layout effect) when the DOM change happens in another
 * component. Under `prefers-reduced-motion` nothing moves: `play()` resolves at once.
 * Elements that did not move, are detached, or lack WAAPI (`Element.animate`, e.g. jsdom) are
 * skipped. A running FLIP on an element is cancelled by the next one, which starts from the
 * element's on-screen position, so rapid toggles never jump.
 */

import { useCallback, useEffect, useLayoutEffect, useRef } from "react";

import { DURATION, EASING, prefersReducedMotion } from "@/lib/motion";

export interface FlipOptions {
  /** Milliseconds; default `DURATION.unfold` (240). */
  duration?: number;
  /** Default `EASING.out`. */
  easing?: string;
  /**
   * Larger moves start from this distance instead (the element was off-screen anyway), so a
   * long jump never streaks across the page. Default: the window height.
   */
  maxDistance?: number;
}

export type FlipSnapshot = Map<HTMLElement, DOMRectReadOnly>;

const running = new WeakMap<HTMLElement, Animation>();

/** First: the on-screen rectangles of `elements`, transforms of running FLIPs included. */
export function captureRects(elements: Iterable<HTMLElement>): FlipSnapshot {
  const snapshot: FlipSnapshot = new Map();
  for (const element of elements) snapshot.set(element, element.getBoundingClientRect());
  return snapshot;
}

function clamp(value: number, limit: number): number {
  return Math.max(-limit, Math.min(limit, value));
}

/**
 * Last, Invert, Play for a snapshot taken before a layout change. Returns the started
 * animations (empty under reduced motion or when nothing moved).
 */
export function playFlip(first: FlipSnapshot, options: FlipOptions = {}): Animation[] {
  if (first.size === 0 || prefersReducedMotion()) return [];
  const duration = options.duration ?? DURATION.unfold;
  const easing = options.easing ?? EASING.out;
  const limit = options.maxDistance ?? (typeof window === "undefined" ? 1000 : window.innerHeight);

  // Reads first (one layout), then writes: no layout thrashing between elements.
  const moves: Array<{ element: HTMLElement; dx: number; dy: number }> = [];
  for (const element of first.keys()) running.get(element)?.cancel();
  for (const [element, before] of first) {
    if (!element.isConnected || typeof element.animate !== "function") continue;
    const after = element.getBoundingClientRect();
    const dx = before.left - after.left;
    const dy = before.top - after.top;
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5) continue;
    moves.push({ element, dx: clamp(dx, limit), dy: clamp(dy, limit) });
  }

  return moves.map(({ element, dx, dy }) => {
    const animation = element.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0, 0)" }],
      { duration, easing },
    );
    running.set(element, animation);
    const forget = (): void => {
      if (running.get(element) === animation) running.delete(element);
    };
    animation.addEventListener("finish", forget);
    animation.addEventListener("cancel", forget);
    return animation;
  });
}

/** Resolves when every animation has finished or was cancelled. */
export function settled(animations: readonly Animation[]): Promise<void> {
  return Promise.all(animations.map((animation) => animation.finished.catch(() => undefined))).then(
    () => undefined,
  );
}

export interface Flip {
  /**
   * First: record where `elements` are now. Call right before the state change; `options`
   * apply to the play that follows (e.g. a shorter duration for a collapse).
   */
  capture: (elements: Iterable<HTMLElement>, options?: FlipOptions) => void;
  /** Last/Invert/Play the pending capture now (also done automatically after the next render). */
  play: (options?: FlipOptions) => Animation[];
}

/** FLIP bound to a component: captures before a change, plays after its next render. */
export function useFlip(options: FlipOptions = {}): Flip {
  const pending = useRef<{ first: FlipSnapshot; options?: FlipOptions } | null>(null);
  const optionsRef = useRef(options);
  useEffect(() => {
    optionsRef.current = options;
  });

  const capture = useCallback((elements: Iterable<HTMLElement>, captureOptions?: FlipOptions) => {
    pending.current = { first: captureRects(elements), options: captureOptions };
  }, []);

  const play = useCallback((override?: FlipOptions) => {
    const capture = pending.current;
    pending.current = null;
    if (capture === null) return [];
    return playFlip(capture.first, { ...optionsRef.current, ...capture.options, ...override });
  }, []);

  // After every render, before paint: play a capture taken for this render's change.
  useLayoutEffect(() => {
    if (pending.current !== null) play();
  });

  return { capture, play };
}
