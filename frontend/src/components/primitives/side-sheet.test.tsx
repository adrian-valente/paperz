import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { SideSheet } from "@/components/primitives/side-sheet";
import { installDomStubs } from "@/components/papers/test-mocks";

beforeAll(() => {
  installDomStubs();
});

describe("SideSheet", () => {
  it("shows a floating, non-modal sheet titled by its title, closable", async () => {
    const onOpenChange = vi.fn();
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <SideSheet open onOpenChange={onOpenChange} title="BERT: Pre-training of Deep Bidirectional Transformers">
        <p>J. Devlin, Ming-Wei Chang, Kenton Lee et al.</p>
      </SideSheet>,
    );
    const sheet = screen.getByRole("dialog", { name: /BERT: Pre-training/ });
    expect(sheet).toHaveClass("rounded-xl");
    expect(sheet).not.toHaveAttribute("aria-describedby");
    // Non-modal: nothing else is hidden from assistive technology, no scrim.
    expect(document.querySelector("[data-slot='sheet-overlay']")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(warn).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
    warn.mockRestore();
    error.mockRestore();
  });

  it("shows the narrow-window drawer from the left over a scrim", () => {
    render(
      <SideSheet open onOpenChange={() => {}} title="Navigation" hideTitle variant="drawer" description="Places">
        <nav aria-label="Main" />
      </SideSheet>,
    );
    const drawer = screen.getByRole("dialog", { name: "Navigation" });
    expect(drawer).toHaveAccessibleDescription("Places");
    expect(drawer).toHaveClass("w-(--width-sidebar)");
    expect(document.querySelector("[data-slot='sheet-overlay']")).not.toBeNull();
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
  });
});
