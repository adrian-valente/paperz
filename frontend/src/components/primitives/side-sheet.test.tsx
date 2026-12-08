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

  it("docks to the bottom, keeps the focus and stays open on outside clicks when asked", async () => {
    const onOpenChange = vi.fn();
    const onClickCapture = vi.fn();
    render(
      <>
        <button type="button">Canvas</button>
        <SideSheet
          open
          onOpenChange={onOpenChange}
          side="bottom"
          title="Freehand"
          description={
            <div>
              <p>J. Doe et al.</p>
              <p>2024 · CHI</p>
            </div>
          }
          closeLabel="Close panel"
          testId="graph-sheet"
          onInteractOutside={(event) => event.preventDefault()}
          onOpenAutoFocus={(event) => event.preventDefault()}
          onClickCapture={onClickCapture}
        >
          <a href="/papers/p1">Open paper</a>
        </SideSheet>
      </>,
    );
    const sheet = screen.getByRole("dialog", { name: "Freehand" });
    expect(sheet).toBe(screen.getByTestId("graph-sheet"));
    // 12 px from the window's bottom, above the shell's attribution line under a full-bleed page.
    expect(sheet).toHaveClass("bottom-[calc(0.75rem+var(--shell-bottom-inset,0px))]", "inset-x-3");
    expect(sheet).toHaveAccessibleDescription("J. Doe et al. 2024 · CHI");
    // The focus stays where it was (not moved into the sheet).
    expect(sheet).not.toContainElement(document.activeElement as HTMLElement | null);
    await userEvent.click(screen.getByRole("button", { name: "Canvas" }));
    expect(onOpenChange).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("link", { name: "Open paper" }));
    expect(onClickCapture).toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Close panel" }));
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});
