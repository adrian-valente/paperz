/**
 * The proposal card (sprint 7): confirm writes the proposed text (or the user's edit) through
 * `POST /chat/proposals/{id}/confirm` and refreshes the paper's note query; Dismiss rejects and
 * writes nothing; a 409 shows "Your note changed since; review it" with the current note and the
 * choice to confirm anyway or dismiss.
 */

import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { ProposalCard, proposalViewOf, type ProposalView } from "@/components/chat/proposal-card";
import type { ChatProposalOut } from "@/components/chat/chat-api";
import { fail, installDomStubs, makePaper, mockApi, ok } from "@/components/labels/test-mocks";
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

const PROPOSAL: ChatProposalOut = {
  id: "prop-1",
  paper: makePaper({ id: "paper-1", title: "Attention Is All You Need", citation_key: "vaswani2017attention" }),
  mode: "append",
  text: "Uses multi-head self-attention.",
  status: "pending",
  created_at: "2026-12-15T10:00:00Z",
};

const VIEW: ProposalView = proposalViewOf(PROPOSAL);

function renderCard(view: ProposalView = VIEW) {
  return renderWithProviders(<ProposalCard conversationId="conv-1" proposal={view} />);
}

describe("ProposalCard", () => {
  it("confirms the proposed text as written (no text in the body)", async () => {
    mockApi.POST.mockResolvedValue(ok({ proposal: { ...PROPOSAL, status: "confirmed" }, note: null }));
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/chat/proposals/{proposal_id}/confirm",
        expect.objectContaining({
          params: { path: { proposal_id: "prop-1" } },
          body: { text: null },
        }),
      ),
    );
  });

  it("sends the edited text when the user changed it", async () => {
    mockApi.POST.mockResolvedValue(ok({ proposal: { ...PROPOSAL, status: "confirmed" }, note: null }));
    renderCard();
    const textarea = await screen.findByLabelText("Proposed note text");
    await userEvent.clear(textarea);
    await userEvent.type(textarea, "Edited note.");
    await userEvent.click(screen.getByTestId("proposal-confirm"));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/chat/proposals/{proposal_id}/confirm",
        expect.objectContaining({ body: { text: "Edited note." } }),
      ),
    );
  });

  it("dismisses through the reject route and writes nothing", async () => {
    mockApi.POST.mockResolvedValue(ok({ proposal: { ...PROPOSAL, status: "rejected" }, note: null }));
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-dismiss"));
    await waitFor(() =>
      expect(mockApi.POST).toHaveBeenCalledWith(
        "/api/v1/chat/proposals/{proposal_id}/reject",
        expect.objectContaining({ params: { path: { proposal_id: "prop-1" } } }),
      ),
    );
  });

  it("shows the conflict on C3's exact 409 PaperNote body, with Confirm disabled and Open your note (S11)", async () => {
    // C3's body: {"detail": {"error": "note_changed_since_proposal", "note": {"note_md": …, "updated_at": …}}}
    mockApi.POST.mockResolvedValueOnce(
      fail(409, {
        detail: {
          error: "note_changed_since_proposal",
          note: { note_md: "My newer note.", updated_at: "2026-12-16T09:00:00Z" },
        },
      }),
    );
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    const alert = await screen.findByTestId("proposal-conflict");
    expect(alert).toHaveTextContent("Your note changed since; review it");
    expect(alert).toHaveTextContent("My newer note.");
    // Confirm would 409 again (the snapshot does not change): disabled. Dismiss and the note stay.
    expect(screen.getByTestId("proposal-confirm")).toBeDisabled();
    expect(screen.getByTestId("proposal-dismiss")).toBeEnabled();
    expect(screen.getByTestId("open-your-note")).toBeInTheDocument();
  });

  it("shows an empty current note as such on the conflict (S11)", async () => {
    mockApi.POST.mockResolvedValueOnce(
      fail(409, { detail: { error: "note_changed_since_proposal", note: { note_md: null, updated_at: null } } }),
    );
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    expect(await screen.findByTestId("proposal-conflict")).toHaveTextContent("(Your note is empty.)");
  });

  it("never shows a string detail of another 409 as if it were the note (S11)", async () => {
    mockApi.POST.mockResolvedValueOnce(fail(409, "proposal already rejected"));
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    // No conflict box; the error line carries the detail.
    expect(screen.queryByTestId("proposal-conflict")).toBeNull();
    expect(await screen.findByRole("alert")).toHaveTextContent("proposal already rejected");
  });

  it("shows the decided state after a successful confirm (S17)", async () => {
    mockApi.POST.mockResolvedValue(ok({ proposal: { ...PROPOSAL, status: "confirmed" }, note: null }));
    renderCard();
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    expect(await screen.findByTestId("proposal-decided")).toHaveTextContent("Note updated");
  });

  it("invalidates the paper's note AND detail queries after a confirm (S10)", async () => {
    mockApi.POST.mockResolvedValue(ok({ proposal: { ...PROPOSAL, status: "confirmed" }, note: null }));
    const { queryClient } = renderCard();
    const spy = vi.spyOn(queryClient, "invalidateQueries");
    await userEvent.click(await screen.findByTestId("proposal-confirm"));
    await waitFor(() => {
      const keys = spy.mock.calls.map((call) => (call[0] as { queryKey?: readonly unknown[] })?.queryKey);
      expect(keys).toContainEqual(["papers", "notes", "paper-1"]);
      expect(keys).toContainEqual(["papers", "detail", "paper-1"]);
    });
  });

  it("labels the append mode", async () => {
    renderCard();
    expect(await screen.findByText("Appends to your note")).toBeInTheDocument();
  });

  it("labels the replace mode", async () => {
    renderCard({ ...VIEW, mode: "replace" });
    expect(await screen.findByText("Replaces your note")).toBeInTheDocument();
  });
});
