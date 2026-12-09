import { act, renderHook } from "@testing-library/react";

import { useNow } from "@/components/queue/use-now";

describe("useNow", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-26T12:00:00Z"));
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("returns the current time and re-renders on every interval tick", () => {
    const { result } = renderHook(() => useNow(1000));
    expect(result.current).toBe(new Date("2026-11-26T12:00:00Z").getTime());

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(result.current).toBe(new Date("2026-11-26T12:00:03Z").getTime());
  });

  it("stops ticking after unmount", () => {
    const { result, unmount } = renderHook(() => useNow(500));
    unmount();
    expect(vi.getTimerCount()).toBe(0);
    const before = result.current;
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(result.current).toBe(before);
  });
});
