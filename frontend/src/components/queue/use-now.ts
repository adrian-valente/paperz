import { useEffect, useState } from "react";

/**
 * The current time in milliseconds, re-rendering every `intervalMs`. Drives the client-side
 * ticking elapsed time of the running queue item (from its `started_at`); the item itself
 * refreshes via SSE, only the clock ticks locally.
 */
export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
