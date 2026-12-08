/**
 * The app's one SSE stream, shared: the root layout opens it (`useEvents` in `__root.tsx`) and
 * publishes every parsed event here, so a view that needs the events themselves (not only the
 * cache invalidation), like the Activity page's current analysis sub-step, subscribes with
 * `useLiveEvent` instead of opening a second `EventSource`.
 */

import { useEffect, useRef } from "react";

import type { PaperzEvent } from "@/lib/events";

type Listener = (event: PaperzEvent) => void;

const listeners = new Set<Listener>();

/** Hand an event to every subscriber (called by the root layout's stream). */
export function publishLiveEvent(event: PaperzEvent): void {
  for (const listener of [...listeners]) listener(event);
}

/** Subscribe to the live events for the lifetime of the component; returns nothing. */
export function useLiveEvent(handler: Listener): void {
  const handlerRef = useRef(handler);
  useEffect(() => {
    handlerRef.current = handler;
  });
  useEffect(() => {
    const listener: Listener = (event) => handlerRef.current(event);
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, []);
}
