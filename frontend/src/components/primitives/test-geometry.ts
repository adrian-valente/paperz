/**
 * Test helpers for the primitives: jsdom has no layout and no Web Animations API, so tests give
 * elements rectangles and record `element.animate()` calls.
 */

export interface RecordedAnimation {
  element: Element;
  keyframes: Keyframe[];
  options: KeyframeAnimationOptions;
  animation: Animation;
  finish: () => void;
}

/** Installs a recording `Element.prototype.animate`; returns the calls and a restore function. */
export function recordAnimations(): { calls: RecordedAnimation[]; restore: () => void } {
  const calls: RecordedAnimation[] = [];
  const previous = Element.prototype.animate;
  Element.prototype.animate = function animate(
    this: Element,
    keyframes: Keyframe[] | PropertyIndexedKeyframes | null,
    options?: number | KeyframeAnimationOptions,
  ): Animation {
    const target = new EventTarget();
    let resolveFinished: (value: Animation) => void = () => {};
    const finished = new Promise<Animation>((resolve) => {
      resolveFinished = resolve;
    });
    const animation = Object.assign(target, {
      cancel: () => {
        target.dispatchEvent(new Event("cancel"));
      },
      finished,
    }) as unknown as Animation;
    const finish = (): void => {
      target.dispatchEvent(new Event("finish"));
      resolveFinished(animation);
    };
    calls.push({
      element: this,
      keyframes: (keyframes ?? []) as Keyframe[],
      options: typeof options === "number" ? { duration: options } : (options ?? {}),
      animation,
      finish,
    });
    return animation;
  };
  return {
    calls,
    restore: () => {
      Element.prototype.animate = previous;
    },
  };
}

/** Gives `element` a fixed rectangle (top/left in client coordinates). */
export function setRect(element: Element, rect: { top: number; left?: number; height?: number; width?: number }): void {
  const { top, left = 0, height = 0, width = 100 } = rect;
  element.getBoundingClientRect = () =>
    ({
      top,
      left,
      height,
      width,
      right: left + width,
      bottom: top + height,
      x: left,
      y: top,
      toJSON: () => ({}),
    }) as DOMRect;
}

/** Stubs `matchMedia` so `(prefers-reduced-motion: reduce)` matches `reduced`. */
export function stubReducedMotion(reduced: boolean): void {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("reduce") ? reduced : false,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia;
}
