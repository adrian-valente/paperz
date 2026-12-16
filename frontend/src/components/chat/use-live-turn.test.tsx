/**
 * The live turn hook (sprint 7): sending a message streams its frames into the reducer, a
 * running turn in the detail re-attaches through `GET /chat/turns/{id}/events?after_seq=`, and
 * Stop posts the cancel and keeps reading until `turn.done` (or a short timeout). `fetch` is
 * mocked with SSE bodies.
 *
 * Covered: a stream that ends without a terminal frame re-attaches from `lastSeq` with bounded
 * retries; a mid-stream network error keeps the partial answer and the question; `after_seq`
 * is the live state's lastSeq on retry (0 on a fresh mount); Stop is inert before `turn.started`
 * and otherwise waits for `turn.done`; a 409 on send invalidates the detail; a failed POST
 * resolves false (the composer restores the draft); a refetch between the POST and
 * `turn.started` never starts a second reader; the live copy is superseded by the stored
 * message once the refetched detail carries it.
 */

import { act, render, screen, waitFor } from "@testing-library/react";
import { useEffect, useState } from "react";
import userEvent from "@testing-library/user-event";

import { useLiveTurn } from "@/components/chat/use-live-turn";
import type { ChatConversationDetail } from "@/components/chat/chat-api";

const TURN = "00000000-0000-4000-8000-00000000000a";
const CONV = "00000000-0000-4000-8000-00000000000b";

function sse(frame: Record<string, unknown>): string {
  return `event: ${String(frame.type)}\nid: ${String(frame.seq)}\ndata: ${JSON.stringify(frame)}\n\n`;
}

/** A stream that enqueues `frames` immediately and closes (a clean end). */
function streamResponse(frames: Record<string, unknown>[]): Response {
  const text = frames.map(sse).join("");
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

/** A stream that stays open; `push` enqueues more frames, `close` ends it, `error` fails it. */
function openStream(): {
  response: Response;
  push: (frame: Record<string, unknown>) => void;
  close: () => void;
  error: (e: unknown) => void;
} {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const response = new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        controller = c;
      },
    }),
    { status: 200, headers: { "Content-Type": "text/event-stream" } },
  );
  return {
    response,
    push: (frame) => controller.enqueue(new TextEncoder().encode(sse(frame))),
    close: () => controller.close(),
    error: (e) => controller.error(e),
  };
}

const started = {
  type: "turn.started",
  seq: 1,
  turn_id: TURN,
  conversation_id: CONV,
  user_message_id: "u1",
  assistant_message_id: "a1",
};
const delta = { type: "text.delta", seq: 2, turn_id: TURN, text: "15% of tokens." };
const done = {
  type: "turn.done",
  seq: 3,
  turn_id: TURN,
  status: "completed",
  input_tokens: 10,
  output_tokens: 5,
  cost_usd: 0.012,
  steps: 1,
  tool_calls: 0,
};
const doneCancelled = { ...done, seq: 4, status: "cancelled" };

function message(id: string, role: "user" | "assistant", content: string, status: string | null): ChatConversationDetail["messages"][number] {
  return {
    id,
    turn_id: TURN,
    role,
    content_md: content,
    status: status as never,
    citations: {},
    tool_activity: [],
    cost_usd: role === "assistant" ? 0.012 : null,
    input_tokens: null,
    output_tokens: null,
    created_at: "2026-12-15T10:00:00Z",
  };
}

function detail(runningTurnId: string | null, withStored = false): ChatConversationDetail {
  return {
    conversation: {
      id: CONV,
      scope: "library",
      paper: null,
      title: "t",
      created_at: "2026-12-15T10:00:00Z",
      updated_at: "2026-12-15T10:00:00Z",
      last_message_preview: null,
      total_cost_usd: 0,
      message_count: 0,
    },
    messages: withStored ? [message("u1", "user", "hello", null), message("a1", "assistant", "15% of tokens.", "completed")] : [],
    pending_proposals: [],
    running_turn_id: runningTurnId,
  };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "csrftoken=csrf-secret; path=/";
  renderCountEl = document.createElement("div");
  document.body.appendChild(renderCountEl);
});

afterEach(() => {
  renderCountEl.remove();
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  vi.restoreAllMocks();
});

async function requests(): Promise<Request[]> {
  return Promise.all(fetchMock.mock.calls.map((call) => new Request(`http://localhost${call[0] as string}`, call[1] as RequestInit)));
}

let renderCountEl: HTMLDivElement;

function Harness({
  detail,
  onSettled,
  stopTimeoutMs,
}: {
  detail: ChatConversationDetail | undefined;
  onSettled: () => void;
  stopTimeoutMs?: number;
}) {
  useEffect(() => {
    renderCountEl.textContent = String((Number(renderCountEl.textContent) || 0) + 1);
  });
  const turn = useLiveTurn(CONV, detail, onSettled, stopTimeoutMs === undefined ? {} : { stopTimeoutMs });
  const [sendResult, setSendResult] = useState<string>("");
  return (
    <div>
      <div data-testid="text">{turn.live?.text ?? ""}</div>
      <div data-testid="running">{String(turn.running)}</div>
      <div data-testid="sending">{String(turn.sending)}</div>
      <div data-testid="stop-enabled">{String(turn.stopEnabled)}</div>
      <div data-testid="status">{turn.live?.status ?? ""}</div>
      <div data-testid="cost">{turn.live?.costUsd ?? ""}</div>
      <div data-testid="pending">{turn.pendingUserMessage ?? ""}</div>
      <div data-testid="error">{turn.error ?? ""}</div>
      <div data-testid="send-result">{sendResult}</div>
      <button
        type="button"
        onClick={() => {
          void turn.send("What ratio?").then((ok) => setSendResult(String(ok)));
        }}
      >
        send
      </button>
      <button type="button" onClick={turn.stop}>
        stop
      </button>
    </div>
  );
}

describe("useLiveTurn", () => {
  it("sends a message and applies the streamed frames", async () => {
    fetchMock.mockResolvedValue(streamResponse([started, delta, done]));
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await userEvent.click(screen.getByText("send"));
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    expect(screen.getByTestId("pending")).toHaveTextContent("What ratio?");
    expect(screen.getByTestId("running")).toHaveTextContent("false");
    expect(screen.getByTestId("status")).toHaveTextContent("completed");
    const [request] = (await requests()) as [Request, ...Request[]];
    expect(request.method).toBe("POST");
    expect(new URL(request.url).pathname).toBe(`/api/v1/chat/conversations/${CONV}/messages`);
    expect(request.headers.get("X-CSRF-Token")).toBe("csrf-secret");
    expect(await request.json()).toMatchObject({ content: "What ratio?" });
    expect(onSettled).toHaveBeenCalled();
  });

  it("re-attaches to a running turn of the detail, from after_seq=0", async () => {
    fetchMock.mockResolvedValue(streamResponse([started, delta, done]));
    const onSettled = vi.fn();
    render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    const [request] = (await requests()) as [Request, ...Request[]];
    expect(request.method).toBe("GET");
    expect(new URL(request.url).pathname + new URL(request.url).search).toBe(`/api/v1/chat/turns/${TURN}/events?after_seq=0`);
    expect(onSettled).toHaveBeenCalled();
  });

  it("drops the live copy once the refetched detail carries the stored message", async () => {
    fetchMock.mockResolvedValue(streamResponse([started, delta, done]));
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    rerender(<Harness detail={detail(null, true)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("false"));
    // The stored message took over: the live copy is gone (text, pending question).
    expect(screen.getByTestId("text")).toHaveTextContent("");
    expect(screen.getByTestId("pending")).toHaveTextContent("");
  });

  it("re-attaches from lastSeq when a stream ends without a terminal frame; gives up after 3 retries and recovers (items 1, 12)", async () => {
    // First stream: started + delta, then the connection closes (no turn.done).
    fetchMock.mockResolvedValueOnce(streamResponse([started, delta]));
    // The retries answer 500 (retried; a 4xx would not be — see the next test).
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "boom" }), { status: 500 }));
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    // Bounded retries from lastSeq=2, then the fallback invalidates the detail and marks done.
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("false"), { timeout: 15000 });
    expect(onSettled).toHaveBeenCalled();
    const reqs = await requests();
    const reattaches = reqs.filter((r) => new URL(r.url).pathname.endsWith("/events"));
    expect(reattaches.length).toBe(1 + 3); // initial attach + 3 retries
    expect(new URL(reattaches[1]!.url).search).toBe("?after_seq=2");
    // Gave up: the live copy is marked done — running clears even before the refetch lands.
    expect(screen.getByTestId("running")).toHaveTextContent("false");
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."); // partial kept
    // The refetched detail carries the stored message: the live copy is superseded (recovery).
    rerender(<Harness detail={detail(null, true)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent(""));
    expect(screen.getByTestId("running")).toHaveTextContent("false");
    expect(screen.getByTestId("pending")).toHaveTextContent("");
  }, 20000);

  it("does not retry 4xx on re-attach (a 404 settles immediately and refetches the detail, item 12)", async () => {
    // The very first re-attach answers 404 (the turn just finished server-side).
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "no such turn" }), { status: 404 }));
    const onSettled = vi.fn();
    render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("false"), { timeout: 8000 });
    expect(onSettled).toHaveBeenCalled(); // the detail is refetched on the re-attach failure
    const reqs = await requests();
    const reattaches = reqs.filter((r) => new URL(r.url).pathname.endsWith("/events"));
    expect(reattaches.length).toBe(1); // no retries for 4xx
    expect(screen.getByTestId("error")).toHaveTextContent("That turn is no longer running on the server.");
    expect(screen.getByTestId("running")).toHaveTextContent("false");
  }, 10000);

  it("keeps the partial answer and the question when the stream drops mid-turn (B2)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValueOnce(stream.response);
    // The re-attach attempts keep failing with a network error.
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    const onSettled = vi.fn();
    render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    await act(async () => {
      stream.error(new TypeError("network down"));
    });
    await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("The chat stream failed."), {
      timeout: 15000,
    });
    // The partial answer and the user's question are kept.
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens.");
    expect(screen.getByTestId("pending")).toHaveTextContent("");
    expect(screen.getByTestId("running")).toHaveTextContent("true");
  }, 20000);

  it("resolves false on an immediate send failure and shows a human message (S6)", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "Message too long" }), { status: 422 }));
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("Message too long"));
    expect(screen.getByTestId("text")).toHaveTextContent("");
    expect(screen.getByTestId("pending")).toHaveTextContent("");
    expect(onSettled).not.toHaveBeenCalled();
  });

  it("on a 409 send error, invalidates the detail (re-attach to the running turn) (S6)", async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ detail: "turn already running" }), { status: 409 }));
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await waitFor(() => expect(screen.getByTestId("error")).toHaveTextContent("A turn is already running in this conversation."));
    expect(onSettled).toHaveBeenCalled();
  });

  it("Stop is inert before turn.started and sends no cancel (S2)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValue(stream.response);
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    // No frame yet: Stop is disabled.
    expect(screen.getByTestId("stop-enabled")).toHaveTextContent("false");
    await userEvent.click(screen.getByText("stop"));
    const reqs = await requests();
    expect(reqs.some((r) => new URL(r.url).pathname.endsWith("/cancel"))).toBe(false);
    // turn.started arrives: Stop becomes possible.
    await act(async () => {
      stream.push(started);
    });
    await waitFor(() => expect(screen.getByTestId("stop-enabled")).toHaveTextContent("true"));
  });

  it("Stop posts the cancel, keeps reading until turn.done, and shows the cancelled status and cost (S3)", async () => {
    const stream = openStream();
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/cancel")) return new Response(null, { status: 202 });
      const signal = init?.signal;
      signal?.addEventListener("abort", () => stream.error(new DOMException("aborted", "AbortError")));
      return stream.response;
    });
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} stopTimeoutMs={60000} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    await userEvent.click(screen.getByText("stop"));
    // The cancel was posted and the reader is NOT aborted yet.
    await waitFor(async () => expect((await requests()).some((r) => new URL(r.url).pathname.endsWith("/cancel"))).toBe(true));
    expect(screen.getByTestId("running")).toHaveTextContent("true");
    // turn.done (cancelled) arrives: the turn settles with its status and cost.
    await act(async () => {
      stream.push(doneCancelled);
      stream.close();
    });
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("cancelled"));
    expect(screen.getByTestId("running")).toHaveTextContent("false");
    // The partial answer is kept, with the turn's cost.
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens.");
    expect(screen.getByTestId("cost")).toHaveTextContent("0.012");
    expect(onSettled).toHaveBeenCalled();
  });

  it("Stop's timeout aborts the reader when no turn.done arrives (S3)", async () => {
    const stream = openStream();
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/cancel")) return new Response(null, { status: 202 });
      init?.signal?.addEventListener("abort", () => stream.error(new DOMException("aborted", "AbortError")));
      return stream.response;
    });
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} stopTimeoutMs={50} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("stop-enabled")).toHaveTextContent("true"));
    await userEvent.click(screen.getByText("stop"));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("cancelled"), { timeout: 5000 });
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens.");
    expect(onSettled).toHaveBeenCalled();
  });

  it("a refetch between the POST and turn.started never starts a second reader (nit)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValue(stream.response);
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    // The detail refetches and now reports the running turn: no GET events, no abortRef overwrite.
    rerender(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await act(async () => {
      stream.push(started);
      stream.push(delta);
      stream.push(done);
      stream.close();
    });
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    const reqs = await requests();
    expect(reqs.filter((r) => new URL(r.url).pathname.endsWith("/events")).length).toBe(0);
    expect(reqs.filter((r) => r.method === "POST" && new URL(r.url).pathname.endsWith("/messages")).length).toBe(1);
  });

  it("resolves the send as soon as the turn is accepted (2xx) while the stream continues (item 3)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValue(stream.response);
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    // Accepted on the 2xx: the send promise resolved true even though no frame arrived yet.
    await waitFor(() => expect(screen.getByTestId("send-result")).toHaveTextContent("true"));
    expect(screen.getByTestId("text")).toHaveTextContent("");
    // The stream continues on its own.
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    expect(screen.getByTestId("running")).toHaveTextContent("true");
  });

  it("Stop during a retry wait marks the turn cancelled and settles (item 2)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValueOnce(stream.response);
    fetchMock.mockRejectedValue(new TypeError("fetch failed")); // re-attach attempts fail
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} stopTimeoutMs={50} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    await act(async () => {
      stream.error(new TypeError("network down")); // drop mid-turn: retry wait starts
    });
    await waitFor(() => expect(screen.getByTestId("stop-enabled")).toHaveTextContent("true"));
    await userEvent.click(screen.getByText("stop"));
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("cancelled"), { timeout: 8000 });
    expect(screen.getByTestId("running")).toHaveTextContent("false");
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."); // partial kept
    expect(onSettled).toHaveBeenCalled();
    const reqs = await requests();
    expect(reqs.some((r) => new URL(r.url).pathname.endsWith("/cancel"))).toBe(true);
  }, 10000);

  it("re-attaches a different running turn from after_seq=0, not the previous turn's lastSeq (S4)", async () => {
    const TURN_B = "00000000-0000-4000-8000-00000000000d";
    // The sent turn A finishes at seq 3 (terminal).
    fetchMock.mockResolvedValueOnce(streamResponse([started, delta, done]));
    // The re-attach for turn B stays open.
    const streamB = openStream();
    fetchMock.mockResolvedValue(streamB.response);
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("completed"));
    // The refetched detail now reports another running turn B.
    rerender(<Harness detail={detail(TURN_B)} onSettled={onSettled} />);
    await waitFor(async () => {
      const reqs = await requests();
      const eventsB = reqs.filter((r) => new URL(r.url).pathname.includes(`/turns/${TURN_B}/events`));
      expect(eventsB.length).toBe(1);
      expect(new URL(eventsB[0]!.url).search).toBe("?after_seq=0"); // not A's lastSeq=3
    });
  });

  it("batches several frames of one tick into a single render (rAF batching, S7)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValue(stream.response);
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await act(async () => {
      stream.push(started);
    });
    await waitFor(() => expect(screen.getByTestId("stop-enabled")).toHaveTextContent("true"));
    const before = Number(renderCountEl.textContent);
    await act(async () => {
      stream.push({ type: "text.delta", seq: 2, turn_id: TURN, text: "one " });
      stream.push({ type: "text.delta", seq: 3, turn_id: TURN, text: "two " });
      stream.push({ type: "text.delta", seq: 4, turn_id: TURN, text: "three" });
    });
    // The frames are queued, not applied synchronously in the act block...
    expect(Number(renderCountEl.textContent) - before).toBeLessThanOrEqual(1);
    // ...and one flush applies them all.
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("one two three"));
    expect(Number(renderCountEl.textContent) - before).toBe(1);
  });

  it("keeps the question and refetches when an accepted turn drops before its first frame (item 5)", async () => {
    // 2xx, but the stream errors before any frame.
    const stream = openStream();
    fetchMock.mockResolvedValueOnce(stream.response);
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await waitFor(() => expect(screen.getByTestId("send-result")).toHaveTextContent("true"));
    await act(async () => {
      stream.error(new TypeError("dropped"));
    });
    await waitFor(() => expect(onSettled).toHaveBeenCalled(), { timeout: 8000 });
    // The question stays visible; the send was accepted (no draft restore); an error is shown.
    expect(screen.getByTestId("pending")).toHaveTextContent("What ratio?");
    expect(screen.getByTestId("send-result")).toHaveTextContent("true");
    expect(screen.getByTestId("error")).not.toHaveTextContent("");
    // The refetched detail no longer runs the turn and stores the same question (API restart):
    // the live copy without a turn id is marked done and superseded by the stored message.
    const storedDetail = detail(null, false);
    storedDetail.messages = [
      {
        id: "u1",
        turn_id: TURN,
        role: "user",
        content_md: "What ratio?",
        status: null,
        citations: {},
        tool_activity: [],
        cost_usd: null,
        input_tokens: null,
        output_tokens: null,
        created_at: "2026-12-15T10:00:00Z",
      },
    ];
    rerenderWith(storedDetail);
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("false"));
    expect(screen.getByTestId("pending")).toHaveTextContent("");
    function rerenderWith(next: ChatConversationDetail) {
      rerender(<Harness detail={next} onSettled={onSettled} />);
    }
  }, 10000);

  it("marks the live copy done when clean streams keep ending without turn.done (clean-end give-up path)", async () => {
    // Every stream (initial + retries) ends cleanly with frames but no terminal frame.
    fetchMock.mockImplementation(async () => streamResponse([started, delta]));
    const onSettled = vi.fn();
    render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."));
    // After the bounded retries, the clean-end give-up marks the live copy done.
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("false"), { timeout: 15000 });
    expect(onSettled).toHaveBeenCalled();
    expect(screen.getByTestId("text")).toHaveTextContent("15% of tokens."); // partial kept
    const reqs = await requests();
    expect(reqs.filter((r) => new URL(r.url).pathname.endsWith("/events")).length).toBe(1 + 3);
  }, 20000);

  it("settles when the run's own signal is aborted without Stop while mounted (N1: detail stops running the turn)", async () => {
    // A running turn per the detail; its event stream stays open. A real fetch errors the
    // body when its signal aborts; the mock must do the same.
    const stream = openStream();
    fetchMock.mockImplementation(async (_input: RequestInfo | URL, init?: RequestInit) => {
      init?.signal?.addEventListener("abort", () => stream.error(new DOMException("aborted", "AbortError")));
      return stream.response;
    });
    const onSettled = vi.fn();
    const { rerender } = render(<Harness detail={detail(TURN)} onSettled={onSettled} />);
    await act(async () => {
      stream.push(started);
      stream.push(delta);
    });
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("true"));
    expect(screen.getByTestId("sending")).toHaveTextContent("true");
    // The detail refetches and no longer runs the turn (API restart): the effect cleanup
    // aborts this run's own signal — without Stop, while mounted.
    rerender(<Harness detail={detail(null, true)} onSettled={onSettled} />);
    await waitFor(() => expect(screen.getByTestId("sending")).toHaveTextContent("false"));
    expect(screen.getByTestId("running")).toHaveTextContent("false");
  });

  it("a second send while a turn runs is refused (double-submit guard)", async () => {
    const stream = openStream();
    fetchMock.mockResolvedValue(stream.response);
    const onSettled = vi.fn();
    render(<Harness detail={detail(null)} onSettled={onSettled} />);
    await act(async () => {
      screen.getByText("send").click();
    });
    await act(async () => {
      stream.push(started);
    });
    await waitFor(() => expect(screen.getByTestId("running")).toHaveTextContent("true"));
    await act(async () => {
      screen.getByText("send").click();
    });
    const reqs = await requests();
    expect(reqs.filter((r) => new URL(r.url).pathname.endsWith("/messages")).length).toBe(1);
  });
});
