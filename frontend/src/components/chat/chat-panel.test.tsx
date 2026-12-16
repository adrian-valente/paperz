/**
 * The chat panel (sprint 7): opening it in another scope resets the conversation (S12), the
 * header has "All conversations" (to /chat) and, in a thread, a Back control to the recent list;
 * switching conversations inside the panel remounts the thread (keyed, B1).
 */

import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { useState } from "react";
import { within } from "@testing-library/react";

import { ChatPanelProvider, useChatPanel } from "@/components/chat/chat-panel";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import type { ChatConversationDetail } from "@/components/chat/chat-api";
import { installDomStubs, mockApi, ok } from "@/components/labels/test-mocks";
import { renderWithProviders } from "@/components/labels/test-render";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/labels/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

beforeEach(() => {
  vi.clearAllMocks();
});

const CONV_A = "00000000-0000-4000-8000-0000000000a1";
const CONV_B = "00000000-0000-4000-8000-0000000000b2";

function conversation(id: string, title: string) {
  return {
    id,
    scope: "paper" as const,
    paper: null,
    title,
    created_at: "2026-12-15T09:00:00Z",
    updated_at: "2026-12-15T09:00:00Z",
    last_message_preview: null,
    total_cost_usd: 0.01,
    message_count: 2,
  };
}

function detail(id: string, question: string): ChatConversationDetail {
  return {
    conversation: conversation(id, "t"),
    messages: [
      {
        id: `u-${id}`,
        turn_id: `t-${id}`,
        role: "user",
        content_md: question,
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
    running_turn_id: null,
  };
}

function mockChat() {
  mockApi.GET.mockImplementation(async (path: string, options?: { params?: { path?: { conversation_id?: string } } }) => {
    if (path === "/api/v1/chat/conversations") return ok({ items: [conversation(CONV_A, "Masking?"), conversation(CONV_B, "Low-rank?")], next_cursor: null });
    if (path === "/api/v1/chat/conversations/{conversation_id}") {
      const id = options?.params?.path?.conversation_id ?? CONV_A;
      return ok(detail(id, id === CONV_A ? "What masking ratio?" : "Which papers use low-rank RNNs?"));
    }
    throw new Error(`unexpected GET ${path}`);
  });
}

/** A probe exposing the panel state, plus the buttons to open it. */
function Probe() {
  const panel = useChatPanel();
  return (
    <div>
      <div data-testid="probe-open">{String(panel.open)}</div>
      <div data-testid="probe-scope">{panel.scope.scope}:{panel.scope.paperId ?? ""}</div>
      <div data-testid="probe-conversation">{panel.conversationId ?? ""}</div>
      <button type="button" onClick={() => panel.openPanel({ scope: "paper", paperId: "paper-a" })}>
        open-a
      </button>
      <button type="button" onClick={() => panel.openPanel({ scope: "paper", paperId: "paper-b" })}>
        open-b
      </button>
      <button type="button" onClick={() => panel.openPanel()}>
        open-route
      </button>
      <button type="button" onClick={() => panel.selectConversation(CONV_A)}>
        select-a
      </button>
      <button type="button" onClick={() => panel.selectConversation(CONV_B)}>
        select-b
      </button>
      <ChatPanelProvider>
        <></>
      </ChatPanelProvider>
    </div>
  );
}

function renderPanel(extra?: React.ReactNode) {
  return renderWithProviders(
    <ChatPanelProvider>
      <Probe />
      {extra}
    </ChatPanelProvider>,
  );
}

describe("ChatPanel", () => {
  it("opens with the route's scope, lists the recent conversations, and a scope change resets the conversation (S12)", async () => {
    mockChat();
    renderPanel();
    await userEvent.click(await screen.findByText("open-a"));
    expect(await screen.findByTestId("chat-panel")).toBeInTheDocument();
    expect(await screen.findByTestId("probe-scope")).toHaveTextContent("paper:paper-a");
    expect(screen.getByTestId("probe-conversation")).toHaveTextContent("");
    // The recent list of the scope is shown.
    expect((await screen.findAllByTestId("conversation-row")).length).toBe(2);
    // Select a conversation, then open the panel for another paper: the thread is reset to the list.
    await userEvent.click(await screen.findByText("select-a"));
    expect(await screen.findByTestId("chat-thread")).toBeInTheDocument();
    expect(screen.getByTestId("probe-conversation")).toHaveTextContent(CONV_A);
    await userEvent.click(await screen.findByText("open-b"));
    expect(screen.getByTestId("probe-scope")).toHaveTextContent("paper:paper-b");
    expect(screen.getByTestId("probe-conversation")).toHaveTextContent("");
    await waitFor(() => expect(screen.queryByTestId("chat-thread")).toBeNull());
    expect((await screen.findAllByTestId("conversation-row")).length).toBe(2);
  });

  it("switching conversations inside the panel remounts the thread (B1)", async () => {
    mockChat();
    renderPanel();
    await userEvent.click(await screen.findByText("open-a"));
    await userEvent.click(await screen.findByText("select-a"));
    expect(await screen.findByText("What masking ratio?")).toBeInTheDocument();
    await userEvent.click(await screen.findByText("select-b"));
    expect(await screen.findByText("Which papers use low-rank RNNs?")).toBeInTheDocument();
    expect(screen.queryByText("What masking ratio?")).toBeNull();
  });

  it("Escape outside the panel does not close it; inside does; page handlers still see it (item 1)", async () => {
    mockChat();
    const pageKeydown = vi.fn();
    renderPanel(
      <input aria-label="page field" onKeyDown={pageKeydown} />,
    );
    await userEvent.click(await screen.findByText("open-a"));
    expect(await screen.findByTestId("chat-panel")).toBeInTheDocument();
    // An outside field (e.g. the notes editor): Escape there must not close the chat, and the
    // page's own onKeyDown still receives it (no capture-phase stopPropagation).
    const outside = screen.getByLabelText("page field");
    outside.focus();
    fireEvent.keyDown(outside, { key: "Escape" });
    expect(screen.getByTestId("chat-panel")).toBeInTheDocument();
    expect(pageKeydown).toHaveBeenCalledTimes(1);
    // Focus inside the panel: Escape closes it (Radix handles it).
    const inside = screen.getByTestId("chat-panel").querySelector("textarea, button") as HTMLElement;
    inside.focus();
    fireEvent.keyDown(inside, { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("chat-panel")).toBeNull());
  });

  it("an app Dialog opened while the panel is open still closes on Escape (item 1)", async () => {
    mockChat();
    function DialogProbe() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>
            open dialog
          </button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent>
              <DialogTitle>App dialog</DialogTitle>
              <button type="button">inside</button>
            </DialogContent>
          </Dialog>
        </>
      );
    }
    renderPanel(<DialogProbe />);
    await userEvent.click(await screen.findByText("open-a"));
    expect(await screen.findByTestId("chat-panel")).toBeInTheDocument();
    await userEvent.click(screen.getByText("open dialog"));
    // The dialog is the top layer now: Escape closes it (the panel's onEscapeKeyDown is not
    // even called), and the panel stays open.
    const inside = await screen.findByRole("button", { name: "inside" });
    inside.focus();
    fireEvent.keyDown(inside, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "App dialog" })).toBeNull());
    expect(screen.getByTestId("chat-panel")).toBeInTheDocument();
  });

  it("the delete-confirm dialog inside the panel closes on Escape (item 1)", async () => {
    mockChat();
    mockApi.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: new Response(null, { status: 204 }) });
    renderPanel();
    await userEvent.click(await screen.findByText("open-a"));
    const row = await screen.findAllByTestId("conversation-row");
    await userEvent.click(within(row[0]!).getByRole("button", { name: /Delete/ }));
    const dialog = await screen.findByRole("dialog", { name: "Delete this conversation?" });
    const inside = within(dialog).getByRole("button", { name: "Cancel" });
    inside.focus();
    fireEvent.keyDown(inside, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Delete this conversation?" })).toBeNull());
    // The panel itself stays open.
    expect(screen.getByTestId("chat-panel")).toBeInTheDocument();
  });

  it("Back returns from a conversation to the recent list; All conversations goes to /chat (S12)", async () => {
    mockChat();
    const { router } = renderPanel();
    await userEvent.click(await screen.findByText("open-a"));
    await userEvent.click(await screen.findByText("select-a"));
    expect(await screen.findByTestId("chat-thread")).toBeInTheDocument();
    // All conversations (list view) navigates to /chat.
    await userEvent.click(screen.getByTestId("chat-back-to-list"));
    expect((await screen.findAllByTestId("conversation-row")).length).toBe(2);
    expect(screen.queryByTestId("chat-thread")).toBeNull();
    await userEvent.click(screen.getByTestId("all-conversations"));
    await waitFor(() => expect(router.state.location.pathname).toBe("/chat"));
  });
});
