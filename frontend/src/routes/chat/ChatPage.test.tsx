/**
 * The Chat page (`/chat`, `/chat/$conversationId`): without an id it lists all conversations; with
 * one it also opens the thread (the same components as the panel). The route params are mocked;
 * the API answers from the shared mock.
 */

import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";

import { ChatPage } from "@/routes/chat/ChatPage";
import { installDomStubs, makePaper, mockApi, ok } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

let params: Record<string, string> = {};
const navigate = vi.fn();
let fetchMockGlobal: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMockGlobal = vi.fn();
  vi.stubGlobal("fetch", fetchMockGlobal);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

vi.mock("@tanstack/react-router", async () => {
  const actual = await vi.importActual<typeof import("@tanstack/react-router")>("@tanstack/react-router");
  return {
    ...actual,
    useParams: () => params,
    useNavigate: () => navigate,
  };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
  params = {};
});

const CONV = "00000000-0000-4000-8000-00000000000b";
const CONV2 = "00000000-0000-4000-8000-00000000000c";

function conversation(overrides: Record<string, unknown> = {}) {
  return {
    id: CONV,
    scope: "paper" as const,
    paper: makePaper({ id: "paper-1", title: "Attention Is All You Need" }),
    title: "Masking ratio?",
    created_at: "2026-12-14T09:00:00Z",
    updated_at: "2026-12-15T09:00:00Z",
    last_message_preview: "15%",
    total_cost_usd: 0.012,
    message_count: 2,
    ...overrides,
  };
}

function mockDetail() {
  mockApi.GET.mockImplementation(async (path: string, options?: { params?: { path?: { conversation_id?: string } } }) => {
    if (path === "/api/v1/chat/conversations") return ok({ items: [conversation(), conversation({ id: CONV2, scope: "library", paper: null, title: "Low-rank RNNs?" })], next_cursor: null });
    if (path === "/api/v1/chat/conversations/{conversation_id}") {
      const id = options?.params?.path?.conversation_id ?? CONV;
      if (id === CONV2)
        return ok({
          conversation: conversation({ id: CONV2, scope: "library", paper: null, title: "Low-rank RNNs?" }),
          messages: [
            {
              id: "u9",
              turn_id: "t9",
              role: "user",
              content_md: "Which of my papers use low-rank RNNs?",
              status: null,
              citations: {},
              tool_activity: [],
              cost_usd: null,
              input_tokens: null,
              output_tokens: null,
              created_at: "2026-12-15T09:00:00Z",
            },
          ],
          pending_proposals: [],
          running_turn_id: null,
        });
      return ok({
        conversation: conversation(),
        messages: [
          {
            id: "u1",
            turn_id: "t1",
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
          {
            id: "a1",
            turn_id: "t1",
            role: "assistant",
            content_md: "BERT masks 15% of tokens [@vaswani2017attention, p. 4].",
            status: "completed",
            citations: {
              "@vaswani2017attention, p. 4": {
                citation_key: "vaswani2017attention",
                paper_id: "paper-1",
                page_from: 4,
                page_to: 4,
                status: "verified",
              },
            },
            tool_activity: [
              {
                call_id: "c1",
                name: "search_library",
                label: "Searched your library",
                summary: "8 passages",
                is_error: false,
                duration_ms: 120,
              },
            ],
            cost_usd: 0.012,
            input_tokens: 1000,
            output_tokens: 200,
            created_at: "2026-12-15T10:00:01Z",
          },
        ],
        pending_proposals: [],
        running_turn_id: null,
        });
    }
    throw new Error(`unexpected GET ${path}`);
  });
}

describe("ChatPage", () => {
  it("/chat lists the conversations", async () => {
    mockApi.GET.mockResolvedValue(ok({ items: [conversation()], next_cursor: null }));
    renderWithProviders(<ChatPage />);
    expect(await screen.findByRole("heading", { level: 1, name: "Chat" })).toBeInTheDocument();
    const row = await screen.findByTestId("conversation-row");
    expect(row).toHaveTextContent("Masking ratio?");
    expect(screen.queryByTestId("chat-thread")).toBeNull();
  });

  it("/chat/$conversationId opens the thread with the answer, its chips, activity and cost", async () => {
    params = { conversationId: CONV };
    mockDetail();
    renderWithProviders(<ChatPage />);
    expect(await screen.findByTestId("chat-thread")).toBeInTheDocument();
    // The user message and the streamed answer.
    expect(await screen.findByText("What masking ratio does BERT use?")).toBeInTheDocument();
    const chip = await screen.findByRole("link", { name: "@vaswani2017attention, p. 4" });
    expect(chip).toHaveAttribute("data-citation-status", "verified");
    // The tool activity line and the cost under the answer.
    expect(await screen.findByText(/Searched your library/)).toBeInTheDocument();
    expect(screen.getByTestId("chat-thread")).toHaveTextContent("$0.012");
    // The composer is there and idle (Send is disabled only while the input is empty).
    expect(screen.getByTestId("chat-send")).toBeDisabled();
    await userEvent.type(screen.getByLabelText("Message"), "Follow-up");
    expect(screen.getByTestId("chat-send")).toBeEnabled();
  });

  it("selecting a conversation navigates to /chat/$conversationId", async () => {
    mockApi.GET.mockResolvedValue(ok({ items: [conversation()], next_cursor: null }));
    renderWithProviders(<ChatPage />);
    const row = await screen.findByTestId("conversation-row");
    await userEventClick(row);
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ to: "/chat/$conversationId", params: { conversationId: CONV } }),
    );
  });

  it("switching conversation with a live turn in the old one shows the new thread, not the old one's (B1)", async () => {
    params = { conversationId: CONV };
    // The first conversation has a RUNNING turn: its stream stays open (started frame only).
    const TURN_A = "00000000-0000-4000-8000-00000000000e";
    mockApi.GET.mockImplementation(async (path: string, options?: { params?: { path?: { conversation_id?: string } } }) => {
      if (path === "/api/v1/chat/conversations")
        return ok({ items: [conversation(), conversation({ id: CONV2, scope: "library", paper: null, title: "Low-rank RNNs?" })], next_cursor: null });
      if (path === "/api/v1/chat/conversations/{conversation_id}") {
        const id = options?.params?.path?.conversation_id ?? CONV;
        if (id === CONV2)
          return ok({
            conversation: conversation({ id: CONV2, scope: "library", paper: null, title: "Low-rank RNNs?" }),
            messages: [
              {
                id: "u9",
                turn_id: "t9",
                role: "user",
                content_md: "Which of my papers use low-rank RNNs?",
                status: null,
                citations: {},
                tool_activity: [],
                cost_usd: null,
                input_tokens: null,
                output_tokens: null,
                created_at: "2026-12-15T09:00:00Z",
              },
            ],
            pending_proposals: [],
            running_turn_id: null,
          });
        return ok({
          conversation: conversation(),
          messages: [
            {
              id: "u1",
              turn_id: TURN_A,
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
          ],
          pending_proposals: [],
          running_turn_id: TURN_A,
        });
      }
      throw new Error(`unexpected GET ${path}`);
    });
    // The running turn's event stream stays open after turn.started.
    let push!: (frame: Record<string, unknown>) => void;
    fetchMockGlobal.mockImplementation(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
      if (url.includes("/events")) {
        const body = new ReadableStream<Uint8Array>({
          start(controller) {
            push = (frame) => controller.enqueue(new TextEncoder().encode(`event: ${String(frame.type)}\nid: ${String(frame.seq)}\ndata: ${JSON.stringify(frame)}\n\n`));
            push({
              type: "turn.started",
              seq: 1,
              turn_id: TURN_A,
              conversation_id: CONV,
              user_message_id: "u1",
              assistant_message_id: "a1",
            });
          },
        });
        return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      throw new Error(`unexpected fetch ${url}`);
    });
    // The page stays mounted while the route param changes (as TanStack Router does).
    let bump: () => void = () => {};
    function Harness() {
      const [, setN] = useState(0);
      bump = () => setN((n) => n + 1);
      return <ChatPage />;
    }
    renderWithProviders(<Harness />);
    expect(await screen.findByText("What masking ratio does BERT use?")).toBeInTheDocument();
    // The old conversation's turn is running: Stop shows.
    expect(await screen.findByTestId("chat-stop")).toBeInTheDocument();
    act(() => {
      params = { conversationId: CONV2 };
      bump();
    });
    expect(await screen.findByText("Which of my papers use low-rank RNNs?")).toBeInTheDocument();
    // The old conversation's question and its Stop are gone.
    expect(screen.queryByText("What masking ratio does BERT use?")).toBeNull();
    expect(screen.queryByTestId("chat-stop")).toBeNull();
    fetchMockGlobal.mockReset();
  });
});

async function userEventClick(row: HTMLElement) {
  const { default: userEvent } = await import("@testing-library/user-event");
  await userEvent.click(row.querySelector("button")!);
}
