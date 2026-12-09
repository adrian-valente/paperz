/**
 * `useEvents()` — subscribes to the SSE stream `GET /api/v1/events` (design §9.4) and
 * invalidates TanStack Query keys by event type (`queryKeysForEvent`).
 *
 * Reconnection: `EventSource` is closed on error and reopened manually with exponential
 * backoff + jitter (min 500 ms, max 30 s, reset on a successful open), so a flapping API does
 * not hammer it. Named SSE events (`event: queue.item`) and plain `message` events are both
 * handled. No-ops when `EventSource` is unavailable (SSR/jsdom) or `enabled` is false.
 */

import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { EVENT_TYPES, parseEvent, queryKeysForEvent, type PaperzEvent } from "@/lib/events";

export const EVENTS_URL = "/api/v1/events";

export type EventsConnectionStatus = "connecting" | "open" | "reconnecting";

export interface UseEventsOptions {
  /** Default true. Pass false to pause the stream (e.g. while logged out). */
  enabled?: boolean;
  /** SSE endpoint. Defaults to `/api/v1/events`. */
  url?: string;
  /** Called for every parsed event, after cache invalidation. */
  onEvent?: (event: PaperzEvent) => void;
  /** Backoff floor in ms. Default 500. */
  minReconnectDelayMs?: number;
  /** Backoff ceiling in ms. Default 30000. */
  maxReconnectDelayMs?: number;
}

export interface UseEventsResult {
  status: EventsConnectionStatus;
  /** The most recent event received, for components that want to show live state. */
  lastEvent: PaperzEvent | null;
  /** Connection attempts in the current (re)connect cycle (restarts at 1 after an open). */
  attempts: number;
}

const DEFAULT_MIN_DELAY_MS = 500;
const DEFAULT_MAX_DELAY_MS = 30_000;

/** Exponential backoff with full jitter, in ms. */
export function reconnectDelayMs(attempt: number, minMs: number, maxMs: number): number {
  const exponential = minMs * 2 ** Math.max(0, attempt - 1);
  const capped = Math.min(exponential, maxMs);
  return Math.round(capped * (0.5 + Math.random() / 2));
}

export function useEvents(options: UseEventsOptions = {}): UseEventsResult {
  const {
    enabled = true,
    url = EVENTS_URL,
    onEvent,
    minReconnectDelayMs = DEFAULT_MIN_DELAY_MS,
    maxReconnectDelayMs = DEFAULT_MAX_DELAY_MS,
  } = options;
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<EventsConnectionStatus>("connecting");
  const [lastEvent, setLastEvent] = useState<PaperzEvent | null>(null);
  const [attempts, setAttempts] = useState(0);

  // Keep the latest callback without re-subscribing the stream on every render.
  const onEventRef = useRef(onEvent);
  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    if (!enabled) return;
    if (typeof EventSource === "undefined") return;

    let source: EventSource | null = null;
    let disposed = false;
    let attempt = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const handle = (raw: string): void => {
      const event = parseEvent(raw);
      if (event === null) return;
      setLastEvent(event);
      onEventRef.current?.(event);
      for (const key of queryKeysForEvent(event)) {
        void queryClient.invalidateQueries({ queryKey: key });
      }
    };

    const connect = (): void => {
      if (disposed) return;
      attempt += 1;
      setAttempts(attempt);
      setStatus(attempt === 1 ? "connecting" : "reconnecting");
      const next = new EventSource(url);
      source = next;
      next.onopen = () => {
        if (disposed) return;
        attempt = 0;
        setStatus("open");
      };
      next.onerror = () => {
        if (disposed) return;
        next.close();
        if (source === next) source = null;
        const delay = reconnectDelayMs(attempt, minReconnectDelayMs, maxReconnectDelayMs);
        timer = setTimeout(connect, delay);
      };
      for (const type of EVENT_TYPES) {
        next.addEventListener(type, (raw) => handle((raw as MessageEvent).data));
      }
      next.onmessage = (raw) => handle(raw.data);
    };

    connect();

    return () => {
      disposed = true;
      if (timer !== undefined) clearTimeout(timer);
      source?.close();
      source = null;
    };
  }, [enabled, url, queryClient, minReconnectDelayMs, maxReconnectDelayMs]);

  return { status, lastEvent, attempts };
}
