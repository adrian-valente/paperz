/**
 * The chat thread (sprint 7): on re-attach the stored user's question stays visible (only the
 * assistant message of the live turn is replaced — S5), a refetch during the turn does not
 * duplicate the question bubble or the proposal card (item 11), and the scroll sticks to the
 * bottom only when already near it (S15).
 */

import { screen, waitFor } from "@testing-library/react";

import { ChatThread } from "@/components/chat/chat-thread";
import { isNearBottom } from "@/components/chat/use-live-turn";
import type { ChatConversationDetail } from "@/components/chat/chat-api";
import { installDomStubs, makePaper, mockApi, ok } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

const CONV = "00000000-0000-4000-8000-00000000000b";
const TURN = "00000000-0000-4000-8000-00000000000a";
const PROPOSAL_ID = "00000000-0000-4000-8000-00000000000p";

function sse(frame: Record<string, unknown>): string {
  return `event: ${String(frame.type)}\nid: ${String(frame.seq)}\ndata: ${JSON.stringify(frame)}\n\n`;
}

function detail(withStoredUser: boolean, withProposal = false): ChatConversationDetail {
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
      message_count: 1,
    },
    messages: withStoredUser
      ? [
          {
            id: "u1",
            turn_id: TURN,
            role: "user",
            content_md: "What masking ratio does BERT use?",
            status: null,
            citations: {},
            tool_activity: [],
            cost_usd: null,
            input_tokens: null,
            output_tokens: null,
            created_at: "2026-12-15T10:00:00Z",
          },
        ]
      : [],
    pending_proposals: withProposal
      ? [
          {
            id: PROPOSAL_ID,
            paper: makePaper({ id: "paper-1", title: "BERT", citation_key: "devlin2019bert" }),
            mode: "append" as const,
            text: "proposed",
            status: "pending" as const,
            created_at: "2026-12-15T10:00:00Z",
          },
        ]
      : [],
    running_turn_id: TURN,
  };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "csrftoken=csrf-secret; path=/";
  mockApi.GET.mockImplementation(async (path: string) => {
    if (path === "/api/v1/chat/conversations/{conversation_id}") return ok(detail(true));
    throw new Error(`unexpected GET ${path}`);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "csrftoken=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
  vi.clearAllMocks();
});

function eventsResponse(frames: Record<string, unknown>[]): Response {
  const text = frames.map(sse).join("");
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });
  return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

describe("ChatThread", () => {
  it("keeps the stored question visible on re-attach, exactly once (S5, item 11)", async () => {
    fetchMock.mockResolvedValue(
      eventsResponse([
        {
          type: "turn.started",
          seq: 1,
          turn_id: TURN,
          conversation_id: CONV,
          user_message_id: "u1",
          assistant_message_id: "a1",
        },
        { type: "text.delta", seq: 2, turn_id: TURN, text: "15% of tokens." },
        {
          type: "turn.done",
          seq: 3,
          turn_id: TURN,
          status: "completed",
          input_tokens: 1,
          output_tokens: 1,
          cost_usd: 0.01,
          steps: 1,
          tool_calls: 0,
        },
      ]),
    );
    renderWithProviders(<ChatThread conversationId={CONV} placeholder="Ask…" />);
    await waitFor(() => expect(screen.getByTestId("chat-thread")).toHaveTextContent("15% of tokens."));
    // The question is visible exactly once (stored message; no duplicate pending bubble).
    expect(screen.getAllByText("What masking ratio does BERT use?").length).toBe(1);
  });

  it("does not show the stored pending proposal twice when the live proposal frame arrives (item 11)", async () => {
    // The detail already stores the pending proposal; the live turn streams the same proposal.
    mockApi.GET.mockImplementation(async (path: string) => {
      if (path === "/api/v1/chat/conversations/{conversation_id}") return ok(detail(true, true));
      throw new Error(`unexpected GET ${path}`);
    });
    fetchMock.mockResolvedValue(
      eventsResponse([
        {
          type: "turn.started",
          seq: 1,
          turn_id: TURN,
          conversation_id: CONV,
          user_message_id: "u1",
          assistant_message_id: "a1",
        },
        { type: "text.delta", seq: 2, turn_id: TURN, text: "Here is a note." },
        {
          type: "proposal",
          seq: 3,
          turn_id: TURN,
          proposal_id: PROPOSAL_ID,
          paper_id: "paper-1",
          mode: "append",
          text: "proposed",
        },
      ]),
    );
    renderWithProviders(<ChatThread conversationId={CONV} placeholder="Ask…" />);
    await waitFor(() => expect(screen.getAllByTestId("proposal-card").length).toBe(1));
  });
});

describe("isNearBottom (S15)", () => {
  it("is true only within the threshold of the bottom", () => {
    const element = document.createElement("div");
    Object.defineProperty(element, "scrollHeight", { value: 1000 });
    Object.defineProperty(element, "clientHeight", { value: 400 });
    element.scrollTop = 580; // 1000 - 580 - 400 = 20 < 80
    expect(isNearBottom(element)).toBe(true);
    element.scrollTop = 100; // 500 > 80
    expect(isNearBottom(element)).toBe(false);
  });
});
