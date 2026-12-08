/**
 * The reader toolbar's auto-hide (slide 08): the toolbar leaves while the user scrolls the
 * document and comes back when the pointer moves toward the top of the reader, on a touch, on
 * focus or a reader shortcut (`reveal()`), whenever something it opened is showing (`pinned`:
 * a menu, the search, a popover), and at the very top of the document.
 *
 * Only the user's own scrolling hides it — a wheel, a touch drag or a scroll key just before the
 * scroll event — never a jump made by the reader itself (page input, outline, search hit,
 * annotation), so the control that caused the jump stays where it was.
 */

import { useCallback, useEffect, useRef, useState } from "react";

/** A scroll event this soon after a wheel / touch / key counts as the user's. */
const INTENT_MS = 300;
/** Scrolled less than this from the top: the toolbar is always there. */
const TOP_ZONE_PX = 8;
/** The pointer within this distance of the reader's top brings the toolbar back. */
export const REVEAL_ZONE_PX = 64;

const SCROLL_KEYS: ReadonlySet<string> = new Set([
  "ArrowDown",
  "ArrowUp",
  "PageDown",
  "PageUp",
  "Home",
  "End",
  " ",
]);

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)
  );
}

export interface AutoHide {
  hidden: boolean;
  reveal: () => void;
}

export function useToolbarAutoHide({
  scrollEl,
  frameEl,
  pinned,
}: {
  /** The document's scroll container. */
  scrollEl: HTMLElement | null;
  /** The reader's frame (pointer moves anywhere in it count). */
  frameEl: HTMLElement | null;
  pinned: boolean;
}): AutoHide {
  const [hidden, setHidden] = useState(false);
  const hiddenRef = useRef(false);
  useEffect(() => {
    hiddenRef.current = hidden;
  }, [hidden]);

  const reveal = useCallback(() => {
    if (hiddenRef.current) setHidden(false);
  }, []);

  useEffect(() => {
    if (scrollEl == null) return;
    let intentAt = -Infinity;
    let lastTop = scrollEl.scrollTop;
    const markIntent = (): void => {
      intentAt = performance.now();
    };
    const onKeyDown = (event: KeyboardEvent): void => {
      if (SCROLL_KEYS.has(event.key) && !isTyping(event.target)) markIntent();
    };
    const onScroll = (): void => {
      const top = scrollEl.scrollTop;
      const delta = top - lastTop;
      lastTop = top;
      if (top <= TOP_ZONE_PX) {
        if (hiddenRef.current) setHidden(false);
        return;
      }
      if (!hiddenRef.current && Math.abs(delta) > 2 && performance.now() - intentAt < INTENT_MS) setHidden(true);
    };
    scrollEl.addEventListener("wheel", markIntent, { passive: true });
    scrollEl.addEventListener("touchmove", markIntent, { passive: true });
    scrollEl.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("keydown", onKeyDown);
    return () => {
      scrollEl.removeEventListener("wheel", markIntent);
      scrollEl.removeEventListener("touchmove", markIntent);
      scrollEl.removeEventListener("scroll", onScroll);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [scrollEl]);

  useEffect(() => {
    if (frameEl == null) return;
    const onPointerMove = (event: PointerEvent): void => {
      if (!hiddenRef.current || event.pointerType === "touch") return;
      if (event.clientY - frameEl.getBoundingClientRect().top < REVEAL_ZONE_PX) setHidden(false);
    };
    // A tap (no drag) brings it back on a touch screen, where there is no pointer to move.
    let tapStart: { x: number; y: number } | null = null;
    const onPointerDown = (event: PointerEvent): void => {
      tapStart = event.pointerType === "touch" ? { x: event.clientX, y: event.clientY } : null;
    };
    const onPointerUp = (event: PointerEvent): void => {
      if (tapStart != null && Math.hypot(event.clientX - tapStart.x, event.clientY - tapStart.y) < 10) {
        if (hiddenRef.current) setHidden(false);
      }
      tapStart = null;
    };
    frameEl.addEventListener("pointermove", onPointerMove, { passive: true });
    frameEl.addEventListener("pointerdown", onPointerDown, { passive: true });
    frameEl.addEventListener("pointerup", onPointerUp, { passive: true });
    return () => {
      frameEl.removeEventListener("pointermove", onPointerMove);
      frameEl.removeEventListener("pointerdown", onPointerDown);
      frameEl.removeEventListener("pointerup", onPointerUp);
    };
  }, [frameEl]);

  return { hidden: hidden && !pinned, reveal };
}
