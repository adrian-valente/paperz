/**
 * Adversarial review tests for T47 `annotation-popover.tsx` — lifecycle and payload edge cases:
 *
 * - after a successful save the browser text selection must be cleared (otherwise the stale
 *   selection stays highlighted and the next mouseup over it re-opens the popover);
 * - a selection whose client rects normalize to zero rects must not POST `rects: []` — the frozen
 *   contract requires `rects` `min_length=1` (`backend/paperz/schemas/annotations.py`), so the
 *   create would 422; the Highlight/Save buttons must be disabled instead;
 * - a mousedown outside the popover (toolbar, sidebar, header) must close it — "clicking
 *   elsewhere" (the viewer only reports selection changes for mouseups inside the scroll area).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  ARTIFACT_CURRENT,
  installAnnotationsApi,
} from "@/components/annotations/annotations-test-utils";
import {
  AnnotationPopover,
  type SelectionState,
} from "@/components/annotations/annotation-popover";
import { mockApi } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

/** A selection on page 2: one client rect inside a 612x792 page at (50, 100). */
function makeSelection(overrides: Partial<SelectionState> = {}): SelectionState {
  return {
    pageNumber: 2,
    text: "Some selected text",
    clientRects: [new DOMRect(100, 200, 300, 20)],
    pageRect: new DOMRect(50, 100, 612, 792),
    multiPage: false,
    ...overrides,
  };
}

function renderPopover(selection: SelectionState) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={queryClient}>
      <AnnotationPopover paperId="paper-1" artifactId={ARTIFACT_CURRENT} selection={selection} onClose={onClose} />
    </QueryClientProvider>,
  );
  return { queryClient, onClose };
}

/** Give the window a live (non-collapsed) selection, as after a real text selection. */
function installDomSelection(): void {
  const span = document.createElement("span");
  span.textContent = "Some selected text";
  document.body.appendChild(span);
  const range = document.createRange();
  range.selectNodeContents(span);
  const selection = window.getSelection();
  selection?.removeAllRanges();
  selection?.addRange(range);
}

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [] });
  window.getSelection()?.removeAllRanges();
});

describe("T47 review: popover lifecycle", () => {
  it("clears the browser text selection after a successful save", async () => {
    installDomSelection();
    expect(window.getSelection()?.isCollapsed).toBe(false);
    const { onClose } = renderPopover(makeSelection());
    // fireEvent (unlike userEvent) does not touch the DOM selection, so what remains after the
    // save is what the popover left behind.
    fireEvent.click(screen.getByTestId("popover-highlight"));
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    // The DOM selection must be gone, not left highlighted behind the closed popover.
    expect(window.getSelection()?.isCollapsed ?? true).toBe(true);
  });

  it("does not POST when the selection normalizes to zero rects (contract: rects min_length=1)", async () => {
    // A collapsed/degenerate client rect (zero width) is dropped by the conversion.
    const { onClose } = renderPopover(
      makeSelection({ clientRects: [new DOMRect(100, 200, 0, 20)] }),
    );
    const highlight = screen.getByTestId("popover-highlight");
    // The button must be disabled (or refuse to submit): POSTing `rects: []` is a 422.
    expect(highlight).toBeDisabled();
    await userEvent.click(highlight);
    expect(mockApi.POST).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("closes on a mousedown outside the popover (clicking elsewhere)", async () => {
    const { onClose } = renderPopover(makeSelection());
    // Click somewhere else in the app (toolbar/sidebar/header — outside the popover).
    fireEvent.mouseDown(document.body);
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(mockApi.POST).not.toHaveBeenCalled();
  });

  it("does not close on a mousedown inside the popover itself (regression)", async () => {
    const { onClose } = renderPopover(makeSelection());
    fireEvent.mouseDown(screen.getByTestId("annotation-popover"));
    expect(onClose).not.toHaveBeenCalled();
  });
});
