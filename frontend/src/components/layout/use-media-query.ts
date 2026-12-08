/**
 * `useMediaQuery(query)`: whether a CSS media query matches, re-rendering when it changes.
 * Read synchronously on the first render (no flash of the wrong layout); `fallback` where
 * `matchMedia` is missing (jsdom in unit tests).
 */

import { useCallback, useSyncExternalStore } from "react";

export function useMediaQuery(query: string, fallback = false): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      if (typeof window === "undefined" || typeof window.matchMedia !== "function") return () => {};
      const list = window.matchMedia(query);
      list.addEventListener("change", onChange);
      return () => list.removeEventListener("change", onChange);
    },
    [query],
  );
  const read = useCallback(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return fallback;
    return window.matchMedia(query).matches;
  }, [query, fallback]);
  return useSyncExternalStore(subscribe, read, () => fallback);
}
