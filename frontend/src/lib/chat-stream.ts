/**
 * The chat stream client (sprint 7): the SSE protocol of a turn and the reducer that turns its
 * frames into the live view-model of an answer.
 *
 * Wire format (`POST /chat/conversations/{id}/messages`, `GET /chat/turns/{id}/events?after_seq=`):
 * `text/event-stream`, each frame an SSE event whose `event:` is the frame's `type`, whose `id:`
 * is its `seq`, and whose `data:` is the frame's JSON (a `ChatEvent`: `seq`, `turn_id`, `type`, …).
 * The last frame of a turn is `turn.done` or `turn.error`.
 *
 * - `postChatStream` sends a message with `fetch` + the CSRF header (`withCsrf`) and reads the
 *   frames with `eventsource-parser`; `AbortController` is the Stop (the reader is aborted after
 *   `POST /chat/turns/{id}/cancel`).
 * - `reattachChatStream` re-attaches to a running turn after a reload, from `after_seq`.
 * - Frames are validated as the generated `ChatEvent` union (`parseChatEvent`); anything malformed
 *   is dropped, never thrown.
 * - `reduceFrame` is the pure reducer: it applies one frame to the live view-model and ignores
 *   frames with `seq <= lastSeq`, so re-attached or duplicated frames are no-ops.
 */

import { createParser } from "eventsource-parser";

import type { components } from "@/api/schema";
import { withCsrf } from "@/lib/csrf";
import { notifyUnauthorized } from "@/lib/api";

// --- generated types ---------------------------------------------------------------------------

export type ChatEvent = components["schemas"]["ChatEventEnvelope"]["data"];
export type TurnStatus = components["schemas"]["TurnStatus"];
export type CitationRecord = components["schemas"]["CitationRecord"];
export type ProposalMode = components["schemas"]["ProposalMode"];
export type ChatScope = components["schemas"]["ChatScope"];

/** The chat API paths (the routes of `backend/paperz/api/chat.py`). */
export const CHAT_PATHS = {
  conversations: "/api/v1/chat/conversations",
  conversation: (id: string) => `/api/v1/chat/conversations/${id}` as const,
  messages: (id: string) => `/api/v1/chat/conversations/${id}/messages` as const,
  turnEvents: (turnId: string, afterSeq: number) =>
    `/api/v1/chat/turns/${turnId}/events?after_seq=${afterSeq}` as const,
  turnCancel: (turnId: string) => `/api/v1/chat/turns/${turnId}/cancel` as const,
  proposalConfirm: (id: string) => `/api/v1/chat/proposals/${id}/confirm` as const,
  proposalReject: (id: string) => `/api/v1/chat/proposals/${id}/reject` as const,
  messageSteps: (id: string) => `/api/v1/chat/messages/${id}/steps` as const,
};

// --- frame validation ----------------------------------------------------------------------------

const FRAME_TYPES = new Set([
  "turn.started",
  "text.delta",
  "tool.started",
  "tool.finished",
  "proposal",
  "citations",
  "turn.done",
  "turn.error",
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function str(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function bool(value: unknown): boolean | null {
  return typeof value === "boolean" ? value : null;
}

/**
 * Validate a parsed SSE `data:` payload as one `ChatEvent` frame. Returns `null` for anything that
 * is not a well-formed frame of a known type (dropped, never thrown). Every frame carries `seq`
 * (a positive integer) and `turn_id` (a UUID string); the per-type fields are checked too.
 */
export function parseChatEvent(data: string): ChatEvent | null {
  let raw: unknown;
  try {
    raw = JSON.parse(data);
  } catch {
    return null;
  }
  if (!isRecord(raw)) return null;
  const type = str(raw.type);
  if (type === null || !FRAME_TYPES.has(type)) return null;
  const seq = num(raw.seq);
  const turnId = str(raw.turn_id);
  if (seq === null || seq < 1 || turnId === null) return null;
  switch (type) {
    case "turn.started":
      if (str(raw.conversation_id) === null || str(raw.user_message_id) === null || str(raw.assistant_message_id) === null)
        return null;
      break;
    case "text.delta":
      if (typeof raw.text !== "string") return null;
      break;
    case "tool.started":
      if (str(raw.call_id) === null || str(raw.name) === null || typeof raw.label !== "string") return null;
      break;
    case "tool.finished": {
      if (str(raw.call_id) === null || str(raw.name) === null || typeof raw.summary !== "string") return null;
      if (bool(raw.is_error) === null || num(raw.duration_ms) === null) return null;
      break;
    }
    case "proposal": {
      if (str(raw.proposal_id) === null || str(raw.paper_id) === null) return null;
      if (raw.mode !== "append" && raw.mode !== "replace") return null;
      if (typeof raw.text !== "string") return null;
      break;
    }
    case "citations":
      if (!isRecord(raw.citations)) return null;
      break;
    case "turn.done": {
      const status = str(raw.status);
      if (status === null || !["running", "completed", "cancelled", "budget_exhausted", "failed"].includes(status))
        return null;
      if (num(raw.input_tokens) === null || num(raw.output_tokens) === null || num(raw.cost_usd) === null) return null;
      if (num(raw.steps) === null || num(raw.tool_calls) === null) return null;
      break;
    }
    case "turn.error":
      if (typeof raw.message !== "string") return null;
      break;
  }
  return raw as unknown as ChatEvent;
}

// --- the live view-model of a turn (the reducer's state) ------------------------------------------

/** One tool call of the live answer: started, then finished with its summary. */
export interface LiveTool {
  callId: string;
  name: string;
  label: string;
  summary: string | null;
  isError: boolean;
  durationMs: number | null;
}

/** The note proposal of the live answer (the `proposal` frame). */
export interface LiveProposal {
  proposalId: string;
  paperId: string;
  mode: ProposalMode;
  text: string;
}

/** The live view-model of one turn: text, tool activity, proposal, citations, status, cost. */
export interface TurnStreamState {
  turnId: string;
  /** The highest `seq` applied; frames with a lower or equal `seq` are ignored. */
  lastSeq: number;
  conversationId: string | null;
  assistantMessageId: string | null;
  text: string;
  tools: LiveTool[];
  proposal: LiveProposal | null;
  /** `null` until the `citations` frame: the chips render neutral while streaming. */
  citations: Record<string, CitationRecord> | null;
  status: TurnStatus | null;
  costUsd: number | null;
  inputTokens: number | null;
  outputTokens: number | null;
  error: string | null;
  /** True once `turn.done` or `turn.error` arrived. */
  done: boolean;
}

/** The initial state of a turn (before `turn.started`: the ids are filled by the first frame). */
export function initialTurnStream(turnId = ""): TurnStreamState {
  return {
    turnId,
    lastSeq: 0,
    conversationId: null,
    assistantMessageId: null,
    text: "",
    tools: [],
    proposal: null,
    citations: null,
    status: null,
    costUsd: null,
    inputTokens: null,
    outputTokens: null,
    error: null,
    done: false,
  };
}

/**
 * Apply one frame to the live view-model. Frames with `seq <= state.lastSeq` (already applied:
 * re-attached or duplicated) are ignored, so `reduceFrame` is idempotent per `seq`. A frame of
 * another turn resets the state (a new turn in the same stream slot): the previous turn's
 * partial answer must not carry over. Pure.
 */
export function reduceFrame(state: TurnStreamState, frame: ChatEvent): TurnStreamState {
  if (frame.turn_id !== state.turnId && state.turnId !== "") return reduceFrame(initialTurnStream(frame.turn_id), frame);
  if (frame.seq <= state.lastSeq) return state;
  const next: TurnStreamState = { ...state, lastSeq: frame.seq, turnId: frame.turn_id };
  switch (frame.type) {
    case "turn.started":
      next.conversationId = frame.conversation_id;
      next.assistantMessageId = frame.assistant_message_id;
      break;
    case "text.delta":
      next.text = state.text + frame.text;
      break;
    case "tool.started": {
      const existing = state.tools.findIndex((tool) => tool.callId === frame.call_id);
      const tool: LiveTool = {
        callId: frame.call_id,
        name: frame.name,
        label: frame.label,
        summary: null,
        isError: false,
        durationMs: null,
      };
      next.tools = existing < 0 ? [...state.tools, tool] : state.tools.map((t, i) => (i === existing ? { ...t, ...tool } : t));
      break;
    }
    case "tool.finished": {
      const index = state.tools.findIndex((tool) => tool.callId === frame.call_id);
      const base: LiveTool =
        index >= 0
          ? state.tools[index]!
          : { callId: frame.call_id, name: frame.name, label: frame.name, summary: null, isError: false, durationMs: null };
      const finished: LiveTool = {
        ...base,
        name: frame.name,
        summary: frame.summary,
        isError: frame.is_error,
        durationMs: frame.duration_ms,
      };
      next.tools = index < 0 ? [...state.tools, finished] : state.tools.map((t, i) => (i === index ? finished : t));
      break;
    }
    case "proposal":
      next.proposal = {
        proposalId: frame.proposal_id,
        paperId: frame.paper_id,
        mode: frame.mode,
        text: frame.text,
      };
      break;
    case "citations":
      next.citations = frame.citations as Record<string, CitationRecord>;
      break;
    case "turn.done":
      next.status = frame.status;
      next.costUsd = frame.cost_usd;
      next.inputTokens = frame.input_tokens;
      next.outputTokens = frame.output_tokens;
      next.done = true;
      break;
    case "turn.error":
      next.error = frame.message;
      next.status = "failed";
      next.done = true;
      break;
  }
  return next;
}

// --- the stream client -----------------------------------------------------------------------------

/** Error of a chat stream: a non-2xx response (its `detail` when JSON) or a network failure. */
export class ChatStreamError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ChatStreamError";
    this.status = status;
  }
}

export interface StreamCallbacks {
  /** Every validated frame, in `seq` order (out-of-order frames still arrive, the reducer sorts out). */
  onFrame: (frame: ChatEvent) => void;
  /** The stream ended (the last frame, or the connection closed). `lastSeq` is the highest applied. */
  onEnd?: (lastSeq: number) => void;
  /**
   * Called as soon as the response arrived (before reading the body): `onResponse(response)`
   * lets the caller accept the turn on a 2xx while the stream keeps running on its own.
   */
  onResponse?: (response: Response) => void;
}

/** Headers every chat request sends: JSON, the session cookie, and CSRF on mutating requests. */
function chatHeaders(method: string, extra: Record<string, string> = {}): Headers {
  return withCsrf(new Headers({ Accept: "text/event-stream", "Content-Type": "application/json", ...extra }), method);
}

/** Read a `text/event-stream` response body as validated frames. Returns the highest `seq` seen. */
async function readEventStream(
  response: Response,
  { onFrame, onEnd }: StreamCallbacks,
  signal: AbortSignal,
): Promise<number> {
  if (response.body === null) throw new ChatStreamError("The chat stream has no body.", response.status);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let lastSeq = 0;
  const parser = createParser({
    onEvent: (event) => {
      const frame = parseChatEvent(event.data);
      if (frame === null) return;
      if (frame.seq > lastSeq) lastSeq = frame.seq;
      onFrame(frame);
    },
  });
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      parser.feed(decoder.decode(value, { stream: true }));
    }
    parser.feed(decoder.decode());
  } finally {
    // Stop: release the reader (the abort signal already rejected the pending read).
    if (signal.aborted) reader.releaseLock();
    else void reader.cancel().catch(() => {});
  }
  onEnd?.(lastSeq);
  return lastSeq;
}

/** The body of `POST /chat/conversations/{id}/messages`. */
export interface ChatMessageBody {
  content: string;
  client_message_id: string;
}

/**
 * A client-generated message id (a UUID v4). `crypto.randomUUID` exists only in secure
 * contexts — on `http://<lan-host>:8080` every send would fail — so fall back to
 * `crypto.getRandomValues` (RFC 4122 v4).
 */
export function newClientMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6]! & 0x0f) | 0x40;
  bytes[8] = (bytes[8]! & 0x3f) | 0x80;
  const hex = [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** True when the frame ends the turn (`turn.done` / `turn.error`). */
export function isTerminalFrame(frame: ChatEvent): boolean {
  return frame.type === "turn.done" || frame.type === "turn.error";
}

/** A human message for a stream failure, per status (the raw `detail` is shown for API errors). */
export function humanStreamError(error: unknown): string {
  if (error instanceof ChatStreamError) {
    if (error.status === 409) return "A turn is already running in this conversation.";
    if (error.status === 401) return "You are signed out — the answer could not be sent.";
    if (error.status === 404) return "That turn is no longer running on the server.";
    if (error.status === 422) return error.message;
    if (error.status > 0) return error.message;
    return "The connection to the server dropped.";
  }
  return "The chat stream failed.";
}

/** Run the app's 401 handler (the one the API client uses) for a chat response. */
function notifyIfUnauthorized(response: Response): void {
  if (response.status === 401) notifyUnauthorized(response);
}

/**
 * Send a message and stream its turn's frames (`POST .../messages`). Resolves with the highest
 * `seq` seen when the stream ends (normally on `turn.done` / `turn.error`); rejects with
 * `ChatStreamError` on a non-2xx response. `signal` aborts the reader (Stop).
 */
export async function postChatStream(
  conversationId: string,
  body: ChatMessageBody,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<number> {
  const response = await fetch(CHAT_PATHS.messages(conversationId), {
    method: "POST",
    headers: chatHeaders("POST"),
    credentials: "same-origin",
    body: JSON.stringify(body),
    signal,
  });
  notifyIfUnauthorized(response);
  callbacks.onResponse?.(response);
  if (!response.ok) throw await chatStreamError(response);
  return readEventStream(response, callbacks, signal);
}

/**
 * Re-attach to a running turn (`GET /chat/turns/{id}/events?after_seq=`): the buffered frames after
 * `afterSeq`, then the live ones. Used on reload or remount (`ChatConversationDetail.running_turn_id`).
 */
export async function reattachChatStream(
  turnId: string,
  afterSeq: number,
  callbacks: StreamCallbacks,
  signal: AbortSignal,
): Promise<number> {
  const response = await fetch(CHAT_PATHS.turnEvents(turnId, afterSeq), {
    method: "GET",
    headers: chatHeaders("GET"),
    credentials: "same-origin",
    signal,
  });
  notifyIfUnauthorized(response);
  if (!response.ok) throw await chatStreamError(response);
  return readEventStream(response, callbacks, signal);
}

/** `POST /chat/turns/{id}/cancel` (Stop). Resolves on 202; the reader is aborted by the caller. */
export async function cancelChatTurn(turnId: string, signal?: AbortSignal): Promise<void> {
  const response = await fetch(CHAT_PATHS.turnCancel(turnId), {
    method: "POST",
    headers: chatHeaders("POST", { Accept: "application/json" }),
    credentials: "same-origin",
    signal,
  });
  notifyIfUnauthorized(response);
  if (!response.ok && response.status !== 202) throw await chatStreamError(response);
}

/** A `ChatStreamError` from a failed chat response (its `detail` when the body is JSON). */
async function chatStreamError(response: Response): Promise<ChatStreamError> {
  let message = `Request failed (HTTP ${response.status}).`;
  try {
    const raw: unknown = await response.json();
    if (isRecord(raw) && typeof raw.detail === "string" && raw.detail !== "") message = raw.detail;
  } catch {
    // not JSON: keep the status message
  }
  return new ChatStreamError(message, response.status);
}
