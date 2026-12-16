/**
 * The conversation list (sprint 7): rows with title, scope chip, date and cost; rename commits
 * through `PATCH` on Enter (Escape cancels); delete asks in a confirm dialog and calls `DELETE`.
 */

import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ConversationList } from "@/components/chat/conversation-list";
import type { ChatConversationOut } from "@/components/chat/chat-api";
import { installDomStubs, makePaper, mockApi, ok } from "@/components/labels/test-mocks";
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

function conversation(overrides: Partial<ChatConversationOut> = {}): ChatConversationOut {
  return {
    id: "conv-1",
    scope: "paper",
    paper: makePaper({ id: "paper-1", title: "Attention Is All You Need" }),
    title: "Masking ratio?",
    created_at: "2026-12-14T09:00:00Z",
    updated_at: "2026-12-15T09:00:00Z",
    last_message_preview: "15%",
    total_cost_usd: 0.012,
    message_count: 4,
    ...overrides,
  };
}

function mockList(items: ChatConversationOut[]) {
  mockApi.GET.mockResolvedValue(ok({ items, next_cursor: null }));
}

describe("ConversationList", () => {
  it("lists conversations with title, scope chip, date and cost, and selects one", async () => {
    mockList([conversation(), conversation({ id: "conv-2", scope: "library", paper: null, title: "Low-rank RNNs?", total_cost_usd: 0 })]);
    const onSelect = vi.fn();
    renderWithProviders(<ConversationList filters={{ limit: 10 }} onSelect={onSelect} />);
    const rows = await screen.findAllByTestId("conversation-row");
    const row = rows[0]!;
    expect(row).toHaveTextContent("Masking ratio?");
    expect(within(row).getByTestId("scope-chip")).toHaveAttribute("data-scope", "paper");
    expect(row).toHaveTextContent("$0.012");
    await userEvent.click(within(row).getByRole("button", { name: "Masking ratio?" }));
    expect(onSelect).toHaveBeenCalledWith("conv-1");
    expect(screen.getAllByTestId("conversation-row")[1]).toHaveTextContent("Low-rank RNNs?");
    expect(within(screen.getAllByTestId("conversation-row")[1]!).getByTestId("scope-chip")).toHaveAttribute("data-scope", "library");
  });

  it("renames through PATCH on Enter and cancels on Escape", async () => {
    mockList([conversation()]);
    mockApi.PATCH.mockResolvedValue(ok(conversation({ title: "BERT masking" })));
    renderWithProviders(<ConversationList onSelect={() => {}} />);
    const row = await screen.findByTestId("conversation-row");
    await userEvent.click(within(row).getByRole("button", { name: /Rename/ }));
    const input = within(row).getByLabelText("Conversation title");
    await userEvent.clear(input);
    await userEvent.type(input, "BERT masking{Enter}");
    await waitFor(() =>
      expect(mockApi.PATCH).toHaveBeenCalledWith(
        "/api/v1/chat/conversations/{conversation_id}",
        expect.objectContaining({
          params: { path: { conversation_id: "conv-1" } },
          body: { title: "BERT masking" },
        }),
      ),
    );
  });

  it("renders the rename input outside the row's button (no nested interactive content, S14)", async () => {
    mockList([conversation()]);
    renderWithProviders(<ConversationList onSelect={() => {}} />);
    const row = await screen.findByTestId("conversation-row");
    await userEvent.click(within(row).getByRole("button", { name: /Rename/ }));
    const input = within(row).getByLabelText("Conversation title");
    expect(input.closest("button")).toBeNull();
    expect(row.querySelector("button")).not.toContainElement(input);
  });

  it("Escape keeps the old title and does not call PATCH", async () => {
    mockList([conversation()]);
    renderWithProviders(<ConversationList onSelect={() => {}} />);
    const row = await screen.findByTestId("conversation-row");
    await userEvent.click(within(row).getByRole("button", { name: /Rename/ }));
    const input = within(row).getByLabelText("Conversation title");
    await userEvent.type(input, "nope{Escape}");
    expect(mockApi.PATCH).not.toHaveBeenCalled();
    expect(within(row).getByText("Masking ratio?")).toBeInTheDocument();
  });

  it("deletes after the confirm dialog", async () => {
    mockList([conversation()]);
    mockApi.DELETE.mockResolvedValue({ data: undefined, error: undefined, response: new Response(null, { status: 204 }) });
    const onDeleted = vi.fn();
    renderWithProviders(<ConversationList onSelect={() => {}} onDeleted={onDeleted} />);
    const row = await screen.findByTestId("conversation-row");
    await userEvent.click(within(row).getByRole("button", { name: /Delete/ }));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Delete this conversation?");
    await userEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(mockApi.DELETE).toHaveBeenCalledWith(
        "/api/v1/chat/conversations/{conversation_id}",
        expect.objectContaining({ params: { path: { conversation_id: "conv-1" } } }),
      ),
    );
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith("conv-1"));
  });

  it("shows the empty state", async () => {
    mockList([]);
    renderWithProviders(<ConversationList onSelect={() => {}} />);
    expect(await screen.findByTestId("conversations-empty")).toBeInTheDocument();
  });
});
