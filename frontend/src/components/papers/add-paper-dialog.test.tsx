/**
 * Add-paper dialog: closing it clears the identifier, so a reopened dialog starts empty and can
 * never submit the previous identifier again (a quick close/reopen once re-sent the last DOI).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { AddPaperDialog } from "@/components/papers/add-paper-dialog";
import { installDomStubs } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

beforeAll(() => {
  installDomStubs();
});

function renderDialog() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <AddPaperDialog />
    </QueryClientProvider>,
  );
}

describe("AddPaperDialog", () => {
  it("starts empty again after being closed with an identifier typed", async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(screen.getByRole("button", { name: "Add paper" }));
    const input = await screen.findByLabelText("Identifier or URL");
    await user.type(input, "10.9999/previous-doi");
    expect(input).toHaveValue("10.9999/previous-doi");

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "Add paper" }));
    const reopened = await screen.findByLabelText("Identifier or URL");
    expect(reopened).toHaveValue("");
    expect(within(screen.getByRole("dialog")).getByRole("button", { name: "Add paper" })).toBeDisabled();
  });
});
