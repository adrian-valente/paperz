import {
  cancelChatTurn,
  ChatStreamError,
  initialTurnStream,
  newClientMessageId,
  parseChatEvent,
  postChatStream,
  reattachChatStream,
  reduceFrame,
  type TurnStreamState,
} from "@/lib/chat-stream";
import { setUnauthorizedHandler } from "@/lib/api";

/** An SSE frame as the API sends it: `event:` = type, `id:` = seq, `data:` = the frame JSON. */
function sse(frame: Record<string, unknown>): string {
  return `event: ${String(frame.type)}\nid: ${String(frame.seq)}\ndata: ${JSON.stringify(frame)}\n\n`;
}

/** A `Response` with a `text/event-stream` body of the given frames. */
function streamResponse(frames: Record<string, unknown>[], status = 200): Response {
  const text = frames.map(sse).join("");
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });
  return new Response(body, { status, headers: { "Content-Type": "text/event-stream" } });
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "csrftoken=csrf-secret; path=/";
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  vi.restoreAllMocks();
});

async function lastRequest(): Promise<Request> {
  const call = fetchMock.mock.calls.at(-1);
  if (!call) throw new Error("fetch was not called");
  return new Request(`http://localhost${call[0] as string}`, call[1] as RequestInit);
}

const TURN = "00000000-0000-4000-8000-00000000000a";
const CONV = "00000000-0000-4000-8000-00000000000b";

const started = { type: "turn.started", seq: 1, turn_id: TURN, conversation_id: CONV, user_message_id: "u1", assistant_message_id: "a1" };
const delta1 = { type: "text.delta", seq: 2, turn_id: TURN, text: "BERT uses " };
const delta2 = { type: "text.delta", seq: 3, turn_id: TURN, text: "15%." };
const toolStarted = { type: "tool.started", seq: 4, turn_id: TURN, call_id: "c1", name: "search_library", label: "Searched your library" };
const toolFinished = { type: "tool.finished", seq: 5, turn_id: TURN, call_id: "c1", name: "search_library", summary: "8 passages", is_error: false, duration_ms: 120 };
const citations = { type: "citations", seq: 6, turn_id: TURN, citations: { "@devlin2019bert, p. 4": { citation_key: "devlin2019bert", paper_id: "p1", page_from: 4, page_to: 4, status: "verified" } } };
const done = { type: "turn.done", seq: 7, turn_id: TURN, status: "completed", input_tokens: 100, output_tokens: 20, cost_usd: 0.012, steps: 2, tool_calls: 1 };

describe("parseChatEvent", () => {
  it("validates every frame type", () => {
    for (const frame of [started, delta1, toolStarted, toolFinished, citations, done]) {
      expect(parseChatEvent(JSON.stringify(frame))).toEqual(frame);
    }
    expect(
      parseChatEvent(JSON.stringify({ type: "turn.error", seq: 8, turn_id: TURN, message: "scrubbed" })),
    ).toMatchObject({ type: "turn.error", message: "scrubbed" });
    expect(
      parseChatEvent(JSON.stringify({ type: "proposal", seq: 8, turn_id: TURN, proposal_id: "pr1", paper_id: "p1", mode: "append", text: "note" })),
    ).toMatchObject({ type: "proposal", mode: "append" });
  });

  it("drops malformed payloads", () => {
    expect(parseChatEvent("not json")).toBeNull();
    expect(parseChatEvent("{}")).toBeNull();
    expect(parseChatEvent(JSON.stringify({ type: "unknown.frame", seq: 1, turn_id: TURN }))).toBeNull();
    expect(parseChatEvent(JSON.stringify({ type: "text.delta", seq: 0, turn_id: TURN, text: "x" }))).toBeNull();
    expect(parseChatEvent(JSON.stringify({ type: "text.delta", seq: 2, turn_id: TURN }))).toBeNull();
    expect(parseChatEvent(JSON.stringify({ type: "turn.done", seq: 7, turn_id: TURN, status: "nope", input_tokens: 1, output_tokens: 1, cost_usd: 0, steps: 1, tool_calls: 1 }))).toBeNull();
  });
});

describe("reduceFrame", () => {
  it("applies every frame type in order", () => {
    let state: TurnStreamState = initialTurnStream();
    for (const frame of [started, delta1, delta2, toolStarted, toolFinished, citations, done]) {
      state = reduceFrame(state, frame as never);
    }
    expect(state).toMatchObject({
      turnId: TURN,
      lastSeq: 7,
      conversationId: CONV,
      assistantMessageId: "a1",
      text: "BERT uses 15%.",
      status: "completed",
      costUsd: 0.012,
      inputTokens: 100,
      outputTokens: 20,
      done: true,
      error: null,
    });
    expect(state.tools).toEqual([
      { callId: "c1", name: "search_library", label: "Searched your library", summary: "8 passages", isError: false, durationMs: 120 },
    ]);
    expect(state.citations?.["@devlin2019bert, p. 4"]?.status).toBe("verified");
  });

  it("ignores out-of-order and duplicate seq", () => {
    let state: TurnStreamState = initialTurnStream();
    state = reduceFrame(state, started as never);
    state = reduceFrame(state, delta1 as never);
    const before = state;
    expect(reduceFrame(state, delta1 as never)).toBe(before); // duplicate
    expect(reduceFrame(state, started as never)).toBe(before); // older
    state = reduceFrame(state, { type: "text.delta", seq: 1, turn_id: TURN, text: "ignored" } as never);
    expect(state.text).toBe("BERT uses ");
    state = reduceFrame(state, delta2 as never);
    expect(state.text).toBe("BERT uses 15%.");
    expect(state.lastSeq).toBe(3);
  });

  it("keeps a partial answer on turn.error", () => {
    let state = reduceFrame(initialTurnStream(), delta1 as never);
    state = reduceFrame(state, { type: "turn.error", seq: 9, turn_id: TURN, message: "scrubbed" } as never);
    expect(state).toMatchObject({ text: "BERT uses ", error: "scrubbed", status: "failed", done: true });
  });

  it("resets the state when a frame of another turn arrives (B1)", () => {
    let state: TurnStreamState = initialTurnStream();
    state = reduceFrame(state, started as never);
    state = reduceFrame(state, delta1 as never);
    expect(state.text).toBe("BERT uses ");
    // A frame of turn B resets: the previous turn's text does not carry over.
    const other = { type: "text.delta", seq: 1, turn_id: "other-turn", text: "other" } as never;
    const next = reduceFrame(state, other);
    expect(next.turnId).toBe("other-turn");
    expect(next.text).toBe("other");
    expect(next.lastSeq).toBe(1);
    // A frame of the old turn resets again (each stream slot carries one turn).
    const back = reduceFrame(next, delta2 as never);
    expect(back.turnId).toBe(TURN);
    expect(back.text).toBe("15%.");
  });

  it("records the proposal frame", () => {
    const state = reduceFrame(initialTurnStream(), {
      type: "proposal",
      seq: 3,
      turn_id: TURN,
      proposal_id: "pr1",
      paper_id: "p1",
      mode: "replace",
      text: "hello",
    } as never);
    expect(state.proposal).toEqual({ proposalId: "pr1", paperId: "p1", mode: "replace", text: "hello" });
  });
});

describe("postChatStream", () => {
  it("POSTs JSON with the CSRF header and streams the frames", async () => {
    fetchMock.mockResolvedValue(streamResponse([started, delta1, delta2, done]));
    const frames: unknown[] = [];
    const controller = new AbortController();
    const lastSeq = await postChatStream(
      CONV,
      { content: "What ratio?", client_message_id: "cm-1" },
      { onFrame: (frame) => frames.push(frame) },
      controller.signal,
    );
    const request = await lastRequest();
    expect(request.method).toBe("POST");
    expect(new URL(request.url).pathname).toBe(`/api/v1/chat/conversations/${CONV}/messages`);
    expect(request.headers.get("X-CSRF-Token")).toBe("csrf-secret");
    expect(request.headers.get("Content-Type")).toBe("application/json");
    expect(await request.json()).toEqual({ content: "What ratio?", client_message_id: "cm-1" });
    expect(frames.map((f) => (f as { type: string }).type)).toEqual(["turn.started", "text.delta", "text.delta", "turn.done"]);
    expect(lastSeq).toBe(7);
  });

  it("rejects with ChatStreamError on a non-2xx response", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "too long" }), { status: 422 }));
    await expect(
      postChatStream(CONV, { content: "x", client_message_id: "cm-1" }, { onFrame: () => {} }, new AbortController().signal),
    ).rejects.toMatchObject({ name: "ChatStreamError", status: 422, message: "too long" });
  });

  it("aborts the reader when the signal fires (Stop)", async () => {
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        streamController = controller;
      },
    });
    fetchMock.mockResolvedValue(new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    const controller = new AbortController();
    // A real fetch errors the body when its signal aborts; the mock must do the same.
    controller.signal.addEventListener("abort", () =>
      streamController?.error(new DOMException("This operation was aborted", "AbortError")),
    );
    const frames: string[] = [];
    const done = postChatStream(
      CONV,
      { content: "hi", client_message_id: "cm-1" },
      { onFrame: (frame) => frames.push(frame.type) },
      controller.signal,
    );
    const push = (frame: Record<string, unknown>) => streamController?.enqueue(new TextEncoder().encode(sse(frame)));
    push(started);
    push(delta1);
    await vi.waitFor(() => expect(frames).toEqual(["turn.started", "text.delta"]));
    controller.abort();
    await expect(done).rejects.toMatchObject({ name: "AbortError" });
    expect(frames).toEqual(["turn.started", "text.delta"]); // no further frames after the abort
  });
});

describe("reattachChatStream", () => {
  it("GETs the turn events from after_seq without a CSRF header", async () => {
    fetchMock.mockResolvedValue(streamResponse([delta2, done]));
    const frames: unknown[] = [];
    const lastSeq = await reattachChatStream(
      TURN,
      1,
      { onFrame: (frame) => frames.push(frame) },
      new AbortController().signal,
    );
    const request = await lastRequest();
    expect(request.method).toBe("GET");
    expect(new URL(request.url).pathname + new URL(request.url).search).toBe(`/api/v1/chat/turns/${TURN}/events?after_seq=1`);
    expect(request.headers.get("X-CSRF-Token")).toBeNull();
    expect(frames.map((f) => (f as { type: string }).type)).toEqual(["text.delta", "turn.done"]);
    expect(lastSeq).toBe(7);
  });
});

describe("cancelChatTurn", () => {
  it("POSTs the cancel with CSRF and accepts 202", async () => {
    fetchMock.mockResolvedValue(new Response(null, { status: 202 }));
    await cancelChatTurn(TURN);
    const request = await lastRequest();
    expect(request.method).toBe("POST");
    expect(new URL(request.url).pathname).toBe(`/api/v1/chat/turns/${TURN}/cancel`);
    expect(request.headers.get("X-CSRF-Token")).toBe("csrf-secret");
  });

  it("throws on a failure", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "gone" }), { status: 404 }));
    await expect(cancelChatTurn(TURN)).rejects.toBeInstanceOf(ChatStreamError);
  });
});

describe("newClientMessageId", () => {
  it("uses crypto.randomUUID when available", () => {
    expect(newClientMessageId()).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });

  it("falls back to getRandomValues on insecure contexts (http://<lan-host>)", () => {
    const original = crypto.randomUUID;
    // Simulate a non-secure context: no randomUUID.
    Object.defineProperty(crypto, "randomUUID", { value: undefined, configurable: true });
    try {
      const id = newClientMessageId();
      expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
      expect([...new Set([newClientMessageId(), newClientMessageId()])].length).toBe(2);
    } finally {
      Object.defineProperty(crypto, "randomUUID", { value: original, configurable: true });
    }
  });
});

describe("401 handling", () => {
  it("routes a 401 chat response through the app's unauthorized handler", async () => {
    const handler = vi.fn();
    setUnauthorizedHandler(handler);
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "no session" }), { status: 401 }));
    await expect(
      postChatStream(CONV, { content: "x", client_message_id: "cm-1" }, { onFrame: () => {} }, new AbortController().signal),
    ).rejects.toBeInstanceOf(ChatStreamError);
    expect(handler).toHaveBeenCalledTimes(1);
    setUnauthorizedHandler(null);
  });
});
