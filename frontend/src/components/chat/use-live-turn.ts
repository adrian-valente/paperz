/**
 * The live turn of a conversation (sprint 7): sends a message, streams its frames through
 * `lib/chat-stream.ts` into the reducer, re-attaches to a running turn on reload or remount
 * (`GET /chat/turns/{id}/events?after_seq=` from the detail's `running_turn_id`), and Stop
 * (`POST /chat/turns/{id}/cancel`, then the reader is aborted once `turn.done` arrives or after
 * a short timeout).
 *
 * Robustness: frames are batched to one `requestAnimationFrame` per frame batch; a stream that
 * ends without a terminal frame is re-attached from `lastSeq` with bounded retries (4xx are not
 * retried) before giving up — the live copy is then marked done and the stored message takes
 * over; a mid-stream drop keeps the partial answer and the question; `after_seq` is 0 unless the
 * live state is the same turn; a refetch between the POST and `turn.started` never starts a second
 * reader; a Stop abort is distinguished from an unmount abort; the re-attach effect is
 * StrictMode-safe (its cleanup resets the attach marker).
 *
 * The hook holds the whole live state, so only the component that renders the live answer
 * re-renders per delta — the rest of the thread is memoized on the stored messages.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import type { ChatConversationDetail } from "@/components/chat/chat-api";
import {
  cancelChatTurn,
  ChatStreamError,
  humanStreamError,
  initialTurnStream,
  newClientMessageId,
  postChatStream,
  reattachChatStream,
  reduceFrame,
  type ChatEvent,
  type TurnStreamState,
} from "@/lib/chat-stream";

/** Re-attach attempts when a stream ends (or drops) without a terminal frame. */
const MAX_REATTACH_RETRIES = 3;
/** Backoff before each re-attach attempt, ms. */
const REATTACH_BACKOFF_MS = [500, 1500, 4000] as const;
/** After Stop: keep reading for the `turn.done` this long before aborting the reader, ms. */
const STOP_TIMEOUT_MS = 5000;

/** Bottom-stick threshold for the thread's scroll, px. */
const SCROLL_BOTTOM_THRESHOLD = 80;

export interface LiveTurn {
  /** The live view-model of the running turn; null when none runs. */
  live: TurnStreamState | null;
  /** The user message of the live turn (the stored messages do not have it yet). */
  pendingUserMessage: string | null;
  /** The POST is in flight but no frame arrived yet. */
  sending: boolean;
  /** A send or stream error (shown under the composer). */
  error: string | null;
  /** True while a turn runs (the composer is disabled, Stop shows). */
  running: boolean;
  /** Stop is possible only once `turn.started` arrived (the turn id is then known). */
  stopEnabled: boolean;
  /**
   * Send a message. Resolves as soon as the server accepted the turn (2xx — the draft can be
   * cleared while the answer streams on) or, on an immediate failure, false (the composer
   * restores the draft).
   */
  send: (content: string) => Promise<boolean>;
  stop: () => void;
}

export function useLiveTurn(
  conversationId: string,
  detail: ChatConversationDetail | undefined,
  onSettled: () => void,
  options: { stopTimeoutMs?: number } = {},
): LiveTurn {
  const [live, setLive] = useState<TurnStreamState | null>(null);
  const [pendingUserMessage, setPendingUserMessage] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** The live state, updated synchronously with each frame batch (not only in an effect). */
  const liveRef = useRef<TurnStreamState | null>(null);
  /** The current turn's id, set synchronously on the first frame. */
  const turnIdRef = useRef("");
  const abortRef = useRef<AbortController | null>(null);
  /** A send is in flight: no second reader, no abortRef overwrite. */
  const inFlightRef = useRef(false);
  /** Double-submit guard, set synchronously in send (not via an effect). */
  const activeRef = useRef(false);
  /** Set by Stop: distinguishes a Stop abort from an unmount abort. */
  const stoppedRef = useRef(false);
  /** Set when the server accepted the send (2xx), even if the stream drops before the first frame. */
  const acceptedRef = useRef(false);
  /** Set on unmount, so abort handling can tell an unmount apart from a superseded run. */
  const unmountedRef = useRef(false);
  /** Turns already finished in this mount: never re-attach to them again. */
  const settledRef = useRef<Set<string>>(new Set());
  /** The running turn this mount already attached to. */
  const attachedRef = useRef<string | null>(null);
  /** Frames waiting for the next animation frame (batch live updates). */
  const frameQueueRef = useRef<ChatEvent[]>([]);
  const rafRef = useRef<number | null>(null);
  const stopTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** The retry-wait timer and its resolver, cleared on unmount (resolves false). */
  const waitTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const waitResolveRef = useRef<((done: boolean) => void) | null>(null);
  const onSettledRef = useRef(onSettled);
  useEffect(() => {
    onSettledRef.current = onSettled;
  }, [onSettled]);

  const clearStopTimer = () => {
    if (stopTimerRef.current !== null) {
      clearTimeout(stopTimerRef.current);
      stopTimerRef.current = null;
    }
  };
  const clearWaitTimer = () => {
    if (waitTimerRef.current !== null) {
      clearTimeout(waitTimerRef.current);
      waitTimerRef.current = null;
      waitResolveRef.current?.(false);
      waitResolveRef.current = null;
    }
  };

  /** Apply the queued frames now (one state update); used by the rAF batch and at stream end. */
  const flushFrames = useCallback(() => {
    if (rafRef.current !== null) {
      cancelAnimationFrame(rafRef.current);
      rafRef.current = null;
    }
    const frames = frameQueueRef.current;
    frameQueueRef.current = [];
    if (frames.length === 0) return;
    let next = liveRef.current ?? initialTurnStream(frames[0]!.turn_id);
    for (const queued of frames) next = reduceFrame(next, queued);
    liveRef.current = next;
    setLive(next);
  }, []);

  /** Queue a frame; one rAF flush applies the whole batch in one state update. */
  const applyFrame = useCallback(
    (frame: ChatEvent) => {
      turnIdRef.current = frame.turn_id;
      frameQueueRef.current.push(frame);
      if (rafRef.current !== null) return;
      rafRef.current = requestAnimationFrame(() => {
        rafRef.current = null;
        flushFrames();
      });
    },
    [flushFrames],
  );

  /** The stream ended (or was stopped): settle the turn and refresh the stored messages. */
  const finish = useCallback(() => {
    clearStopTimer();
    clearWaitTimer();
    if (turnIdRef.current !== "") settledRef.current.add(turnIdRef.current);
    setSending(false);
    onSettledRef.current();
  }, []);

  /** Mark the live copy done (stopped/failed) so `running` clears even before the refetch lands. */
  const markDone = useCallback((status: "cancelled" | "failed") => {
    setLive((previous) =>
      previous === null || previous.done ? previous : { ...previous, done: true, status: previous.status ?? status },
    );
  }, []);

  /** Wait `ms`, cancellable on unmount; resolves false when the wait was cancelled. */
  const cancellableSleep = useCallback((ms: number): Promise<boolean> => {
    clearWaitTimer();
    return new Promise((resolve) => {
      waitResolveRef.current = resolve;
      waitTimerRef.current = setTimeout(() => {
        waitTimerRef.current = null;
        waitResolveRef.current = null;
        resolve(true);
      }, ms);
    });
  }, []);

  /**
   * Run one stream (a send or a re-attach), retrying as a re-attach from `lastSeq` when it ends
   * without a terminal frame or drops mid-turn — up to `MAX_REATTACH_RETRIES` times, never for
   * 4xx — before giving up (the live copy is marked done and the detail is refetched).
   * Resolves false only when the POST itself failed (nothing streamed: the draft is restored).
   */
  const runTurn = useCallback(
    async (start: () => Promise<unknown>, isReattach: boolean, signal: AbortSignal): Promise<boolean> => {
      let starter = start;
      for (let attempt = 0; ; attempt += 1) {
        let streamError: unknown;
        let threw = false;
        try {
          await starter();
          flushFrames(); // the stream may have ended before the rAF batch ran
        } catch (error) {
          threw = true;
          streamError = error;
          flushFrames();
        }
        if (threw) {
          const error = streamError;
          if (signal.aborted) {
            if (stoppedRef.current) {
              // Stop's timeout fired (possibly during a retry wait): stopped, not stuck.
              stoppedRef.current = false;
              markDone("cancelled");
              finish();
            } else if (!unmountedRef.current) {
              // Aborted by a superseding run (e.g. the detail stopped running the turn before
              // turn.done): settle, so sending clears and the composer unlocks.
              finish();
            }
            return true;
          }
          setError(humanStreamError(error));
          const is4xx = error instanceof ChatStreamError && error.status >= 400 && error.status < 500;
          if (isReattach || (error instanceof ChatStreamError && error.status === 409)) {
            // A failed re-attach (the turn just finished, an API restart): refetch the detail.
            onSettledRef.current();
          }
          const current = liveRef.current;
          if (current === null || current.lastSeq === 0) {
            if (acceptedRef.current) {
              // Accepted (2xx) then dropped before the first frame: keep the question visible and
              // refetch — the detail's running_turn_id triggers a re-attach to the running turn.
              // Mark the live copy done: it has no turn id, so the stored message cannot supersede it.
              markDone("failed");
              setSending(false);
              onSettledRef.current();
              return true;
            }
            // The POST failed: no turn, no frames — clear the live copy, the composer restores the draft.
            setLive(null);
            setPendingUserMessage(null);
            setSending(false);
            return false;
          }
          if (!is4xx && attempt < MAX_REATTACH_RETRIES && current.turnId !== "") {
            // Mid-stream drop with a partial answer: keep it visible; retry from lastSeq.
            const waited = await cancellableSleep(REATTACH_BACKOFF_MS[Math.min(attempt, REATTACH_BACKOFF_MS.length - 1)]!);
            if (!waited) return true; // cancelled (unmount): the loop ends quietly
            if (signal.aborted) {
              if (stoppedRef.current) {
                stoppedRef.current = false;
                markDone("cancelled");
                finish();
              } else {
                finish(); // aborted by a superseding run: settle quietly, no error
              }
              return true;
            }
            starter = () => reattachChatStream(current.turnId, current.lastSeq, { onFrame: applyFrame }, signal);
            continue;
          }
          // Retries are out (or a 4xx): give up — mark the live copy done and refetch the detail.
          markDone("failed");
          finish();
          return true;
        }
        const current = liveRef.current;
        const terminal = current !== null && current.done;
        if (!terminal && current !== null && current.turnId !== "" && attempt < MAX_REATTACH_RETRIES) {
          // The stream ended without turn.done (proxy restart, network drop): re-attach.
          const waited = await cancellableSleep(REATTACH_BACKOFF_MS[Math.min(attempt, REATTACH_BACKOFF_MS.length - 1)]!);
          if (!waited) return true;
          if (signal.aborted) {
            if (stoppedRef.current) {
              stoppedRef.current = false;
              markDone("cancelled");
              finish();
            }
            return true;
          }
          starter = () =>
            reattachChatStream(current.turnId, current.lastSeq, { onFrame: applyFrame }, abortRef.current!.signal);
          continue;
        }
        if (!terminal) markDone("failed"); // gave up: the live copy must not stay "running"
        finish();
        return true;
      }
    },
    [applyFrame, cancellableSleep, finish, flushFrames, markDone],
  );

  const send = useCallback(
    async (content: string): Promise<boolean> => {
      if (activeRef.current) return false; // a turn already runs or a send is in flight
      const trimmed = content.trim();
      if (trimmed === "") return false;
      activeRef.current = true;
      inFlightRef.current = true;
      stoppedRef.current = false;
      acceptedRef.current = false;
      setError(null);
      setPendingUserMessage(trimmed);
      setSending(true);
      turnIdRef.current = "";
      setLive(initialTurnStream());
      liveRef.current = initialTurnStream();
      const controller = new AbortController();
      abortRef.current = controller;
      // Resolve as soon as the server accepts the turn (2xx); the stream keeps running on its own.
      let resolveAccepted!: (accepted: boolean) => void;
      const accepted = new Promise<boolean>((resolve) => {
        resolveAccepted = resolve;
      });
      void runTurn(
        () =>
          postChatStream(
            conversationId,
            { content: trimmed, client_message_id: newClientMessageId() },
            {
              onFrame: applyFrame,
              onResponse: (response) => {
                if (response.ok) {
                  acceptedRef.current = true;
                  resolveAccepted(true);
                }
              },
            },
            controller.signal,
          ),
        false,
        controller.signal,
      ).then((ok) => {
        inFlightRef.current = false;
        activeRef.current = false;
        if (!ok) resolveAccepted(false);
      });
      return accepted;
    },
    [applyFrame, conversationId, runTurn],
  );

  const stop = useCallback(() => {
    const turnId = turnIdRef.current;
    if (turnId === "") return; // Stop is disabled until turn.started (the id is then known)
    stoppedRef.current = true;
    void cancelChatTurn(turnId).catch(() => {});
    // Keep reading until turn.done (status, cost) arrives; abort after the timeout.
    clearStopTimer();
    stopTimerRef.current = setTimeout(() => {
      stopTimerRef.current = null;
      abortRef.current?.abort();
    }, options.stopTimeoutMs ?? STOP_TIMEOUT_MS);
  }, [options.stopTimeoutMs]);

  // Re-attach on reload or remount: the detail says a turn runs — replay its buffered frames.
  // `after_seq` is the live state's lastSeq only when it is the same turn (a new turn starts at 1).
  const runningTurnId = detail?.running_turn_id ?? null;
  useEffect(() => {
    if (runningTurnId === null || settledRef.current.has(runningTurnId) || attachedRef.current === runningTurnId) return;
    if (inFlightRef.current) return; // a send is in flight: never a second reader
    const current = liveRef.current;
    if (current !== null && current.turnId === runningTurnId) {
      attachedRef.current = runningTurnId; // already streaming it (a send in this mount)
      return;
    }
    attachedRef.current = runningTurnId;
    setError(null); // a re-attach takes over (e.g. after a 409): clear the stale error text
    const afterSeq = current !== null && current.turnId === runningTurnId ? current.lastSeq : 0;
    const controller = new AbortController();
    abortRef.current = controller;
    setSending(true);
    void runTurn(
      () => reattachChatStream(runningTurnId, afterSeq, { onFrame: applyFrame }, controller.signal),
      true,
      controller.signal,
    );
    // StrictMode-safe: the cleanup aborts this attempt and lets the re-run re-attach.
    return () => {
      controller.abort();
      if (attachedRef.current === runningTurnId) attachedRef.current = null;
    };
  }, [applyFrame, runningTurnId, runTurn]);

  // Unmount: cancel the rAF, clear the timers, abort whatever stream is open.
  useEffect(
    () => () => {
      unmountedRef.current = true;
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      clearStopTimer();
      clearWaitTimer();
      abortRef.current?.abort();
    },
    [],
  );

  // The stored message takes over from the live copy once the refetched detail carries it and the
  // detail no longer reports this turn as running (null, or another turn) — derived, not set.
  const storedMessageId = live !== null ? live.assistantMessageId : null;
  const liveSuperseded =
    live !== null &&
    detail !== undefined &&
    (detail.running_turn_id === null || detail.running_turn_id !== live.turnId) &&
    (storedMessageId !== null
      ? detail.messages.some((message) => message.id === storedMessageId)
      : // No turn id yet (accepted then dropped): the stored user message with the same text
        // takes over.
        live.turnId === "" &&
        pendingUserMessage !== null &&
        detail.messages.some((message) => message.role === "user" && message.content_md === pendingUserMessage));
  const effectiveLive = liveSuperseded ? null : live;

  return {
    live: effectiveLive,
    pendingUserMessage: liveSuperseded ? null : pendingUserMessage,
    sending,
    error,
    running: effectiveLive !== null && !effectiveLive.done,
    stopEnabled: effectiveLive !== null && !effectiveLive.done && effectiveLive.turnId !== "",
    send,
    stop,
  };
}

/** Whether a scroll container is near its bottom (stick-to-bottom), px threshold. */
export function isNearBottom(element: HTMLElement, threshold = SCROLL_BOTTOM_THRESHOLD): boolean {
  return element.scrollHeight - element.scrollTop - element.clientHeight < threshold;
}
