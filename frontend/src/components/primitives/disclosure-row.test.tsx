/**
 * DisclosureRow / DisclosureGroup tests: closed rows show title, preview and count; the panel
 * renders on first open and stays mounted; Esc collapses the focused open row; the open state is
 * remembered per scope; unfold is FLIP + fade (transform/opacity only) and a cross-fade under
 * reduced motion.
 */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { DisclosureGroup, DisclosureRow } from "@/components/primitives/disclosure-row";
import { DISCLOSURE_STORAGE_KEY, resetDisclosureMemoryCache } from "@/components/primitives/disclosure-memory";
import { recordAnimations, stubReducedMotion } from "@/components/primitives/test-geometry";

const originalMatchMedia = window.matchMedia;

beforeEach(() => {
  window.localStorage.clear();
  resetDisclosureMemoryCache();
  stubReducedMotion(false);
});

afterEach(() => {
  window.matchMedia = originalMatchMedia;
});

function Stack({ scope, onOpenChange }: { scope?: string; onOpenChange?: (open: boolean) => void }) {
  return (
    <DisclosureGroup label="Reading">
      <DisclosureRow
        id="summary"
        rememberScope={scope}
        title="Summary"
        preview="BERT pre-trains a deep bidirectional Transformer"
        count="8 fields"
        onOpenChange={onOpenChange}
      >
        <p>Summary body</p>
        <button type="button">Expand all</button>
      </DisclosureRow>
      <DisclosureRow id="references" rememberScope={scope} title="References" count={63} stale="Citation types out of date">
        <p>Reference list</p>
      </DisclosureRow>
    </DisclosureGroup>
  );
}

function header(name: string): HTMLElement {
  return screen.getByRole("button", { name });
}

describe("DisclosureRow", () => {
  it("shows a closed row with its preview and count, the panel not yet rendered", () => {
    render(<Stack />);
    const summary = header("Summary");
    expect(summary).toHaveAttribute("aria-expanded", "false");
    expect(summary).toHaveAccessibleDescription(/BERT pre-trains a deep bidirectional Transformer · 8 fields/);
    expect(screen.getByText("BERT pre-trains a deep bidirectional Transformer", { selector: "span:not([hidden])" })).toBeVisible();
    expect(screen.queryByText("Summary body")).not.toBeInTheDocument();
    expect(summary.closest("h3")).not.toBeNull();
  });

  it("unfolds in place, shows Collapse, and stays mounted once closed", async () => {
    const onOpenChange = vi.fn();
    render(<Stack onOpenChange={onOpenChange} />);
    await userEvent.click(header("Summary"));
    expect(header("Summary")).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("Summary body")).toBeVisible();
    expect(within(header("Summary")).getByText("Collapse")).toBeInTheDocument();
    expect(onOpenChange).toHaveBeenLastCalledWith(true);

    await userEvent.click(header("Summary"));
    expect(header("Summary")).toHaveAttribute("aria-expanded", "false");
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
    // Kept mounted (hidden) so reopening is instant.
    expect(screen.getByText("Summary body")).not.toBeVisible();
  });

  it("names a stale row with its stale label", () => {
    render(<Stack />);
    expect(screen.getByRole("button", { name: "References Citation types out of date" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Citation types out of date" })).toBeInTheDocument();
  });

  it("collapses the focused open row on Esc and returns focus to its header", async () => {
    render(<Stack />);
    await userEvent.click(header("Summary"));
    screen.getByRole("button", { name: "Expand all" }).focus();
    await userEvent.keyboard("{Escape}");
    expect(header("Summary")).toHaveAttribute("aria-expanded", "false");
    expect(header("Summary")).toHaveFocus();
  });

  it("ignores an Esc already handled by an inner widget", async () => {
    render(<Stack />);
    await userEvent.click(header("Summary"));
    const inner = screen.getByRole("button", { name: "Expand all" });
    inner.addEventListener("keydown", (event) => event.preventDefault());
    fireEvent.keyDown(inner, { key: "Escape" });
    expect(header("Summary")).toHaveAttribute("aria-expanded", "true");
  });

  it("remembers open rows per scope", async () => {
    const { unmount } = render(<Stack scope="paper:bert" />);
    await userEvent.click(header("References Citation types out of date"));
    unmount();
    expect(JSON.parse(window.localStorage.getItem(DISCLOSURE_STORAGE_KEY) ?? "[]")).toEqual([
      ["paper:bert", { references: true }],
    ]);

    resetDisclosureMemoryCache();
    const again = render(<Stack scope="paper:bert" />);
    expect(header("References Citation types out of date")).toHaveAttribute("aria-expanded", "true");
    expect(header("Summary")).toHaveAttribute("aria-expanded", "false");

    // Another paper in the same component instance takes that paper's state.
    again.rerender(<Stack scope="paper:freehand" />);
    expect(header("References Citation types out of date")).toHaveAttribute("aria-expanded", "false");
  });

  it("is controllable", async () => {
    const onOpenChange = vi.fn();
    const { rerender } = render(
      <DisclosureRow id="notes" title="Notes" open={false} onOpenChange={onOpenChange}>
        Note text
      </DisclosureRow>,
    );
    await userEvent.click(header("Notes"));
    expect(onOpenChange).toHaveBeenCalledWith(true);
    expect(header("Notes")).toHaveAttribute("aria-expanded", "false");
    rerender(
      <DisclosureRow id="notes" title="Notes" open onOpenChange={onOpenChange}>
        Note text
      </DisclosureRow>,
    );
    expect(screen.getByText("Note text")).toBeVisible();
  });
});

describe("DisclosureRow motion", () => {
  let recorder: ReturnType<typeof recordAnimations>;
  beforeEach(() => {
    recorder = recordAnimations();
  });
  afterEach(() => {
    recorder.restore();
  });

  it("unfolds with FLIP on the rows below and a fade + rise of the panel", () => {
    render(<Stack />);
    const references = document.querySelector("[data-disclosure-row='references']")!;
    // The browser lays the next row out lower once the panel is in.
    const panelShown = () => screen.queryByText("Summary body") !== null;
    references.getBoundingClientRect = () => ({ top: panelShown() ? 400 : 52, left: 0 }) as DOMRect;
    fireEvent.click(header("Summary"));

    const flip = recorder.calls.find((call) => call.element === references);
    expect(flip?.keyframes).toEqual([{ transform: "translate(0px, -348px)" }, { transform: "translate(0, 0)" }]);
    expect(flip?.options.duration).toBe(240);
    const panelElement = screen.getByText("Summary body").parentElement;
    const panel = recorder.calls.find((call) => call.element === panelElement);
    expect(panel?.keyframes).toEqual([
      { opacity: 0, transform: "translateY(6px)" },
      { opacity: 1, transform: "translateY(0)" },
    ]);
    // Only transform and opacity ever animate.
    for (const call of recorder.calls) {
      for (const frame of call.keyframes) {
        expect(Object.keys(frame).every((key) => key === "transform" || key === "opacity")).toBe(true);
      }
    }
  });

  it("fades the panel out of the flow on close, then hides it", () => {
    render(<Stack />);
    fireEvent.click(header("Summary"));
    recorder.calls.length = 0;
    fireEvent.click(header("Summary"));
    const panel = screen.getByText("Summary body").parentElement!;
    expect(panel).toHaveAttribute("data-closing");
    expect(panel).toHaveClass("absolute");
    const fade = recorder.calls.find((call) => call.element === panel);
    expect(fade?.keyframes).toEqual([{ opacity: 1 }, { opacity: 0 }]);
    expect(fade?.options.duration).toBe(180);
    act(() => fade?.finish());
    expect(panel).not.toHaveAttribute("data-closing");
    expect(screen.getByText("Summary body")).not.toBeVisible();
  });

  it("cross-fades without travel under reduced motion", () => {
    stubReducedMotion(true);
    render(<Stack />);
    fireEvent.click(header("Summary"));
    expect(recorder.calls).toHaveLength(1);
    expect(recorder.calls[0]?.keyframes).toEqual([{ opacity: 0 }, { opacity: 1 }]);
    expect(recorder.calls[0]?.options).toMatchObject({ duration: 120, easing: "linear" });
  });
});

describe("DisclosureGroup", () => {
  it("is a section named by its label", () => {
    render(<Stack />);
    const group = screen.getByRole("region", { name: "Reading" });
    expect(within(group).getByRole("heading", { level: 2, name: "Reading" })).toBeInTheDocument();
    expect(within(group).getAllByRole("heading", { level: 3 })).toHaveLength(2);
  });
});
