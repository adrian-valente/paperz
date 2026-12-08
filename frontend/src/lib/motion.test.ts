import { act, renderHook } from "@testing-library/react";

import { DURATION, motionDuration, prefersReducedMotion, useReducedMotion } from "@/lib/motion";

function stubReducedMotion(initial: boolean) {
  const listeners = new Set<() => void>();
  const media = {
    matches: initial,
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  };
  vi.stubGlobal("matchMedia", (query: string) => {
    expect(query).toBe("(prefers-reduced-motion: reduce)");
    return media;
  });
  return {
    set: (matches: boolean) => {
      media.matches = matches;
      for (const listener of listeners) listener();
    },
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("motion tokens", () => {
  it("match the deck's durations", () => {
    expect(DURATION).toEqual({ fast: 120, base: 180, unfold: 240, page: 200, exit: 120 });
  });

  it("reports reduced motion from the media query, false without matchMedia", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(prefersReducedMotion()).toBe(false);
    stubReducedMotion(true);
    expect(prefersReducedMotion()).toBe(true);
  });

  it("turns every move into the 120 ms fade under reduced motion", () => {
    expect(motionDuration("unfold", false)).toBe(240);
    expect(motionDuration("page", false)).toBe(200);
    expect(motionDuration("unfold", true)).toBe(120);
    expect(motionDuration("base", true)).toBe(120);
  });

  it("useReducedMotion follows the system setting live", () => {
    const system = stubReducedMotion(false);
    const { result } = renderHook(() => useReducedMotion());
    expect(result.current).toBe(false);
    act(() => system.set(true));
    expect(result.current).toBe(true);
  });
});
