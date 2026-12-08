/**
 * Tests for the selection popover (`annotation-popover.tsx`, planning T47): color swatches,
 * "Highlight" and "Add note" (with the `MAX_NOTE_CHARS` counter) posting the converted rects,
 * Escape cancelling, the multi-page notice, and the error path (alert shown, optimistic insert
 * rolled back by the hook, popover stays open).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import {
  ARTIFACT_CURRENT,
  installAnnotationsApi,
} from "@/components/annotations/annotations-test-utils";
import {
  AnnotationPopover,
  type SelectionState,
} from "@/components/annotations/annotation-popover";
import { MAX_NOTE_CHARS } from "@/components/annotations/use-annotations";
import { queryKeys } from "@/lib/query-keys";
import type { PaperAnnotationsResponse } from "@/components/annotations/use-annotations";
import { fail, mockApi } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

/** A selection on page 2: one client rect inside a 612x792 page at (50, 100). */
function makeSelection(multiPage = false): SelectionState {
  return {
    pageNumber: 2,
    text: "Some selected text",
    clientRects: [new DOMRect(100, 200, 300, 20)],
    pageRect: new DOMRect(50, 100, 612, 792),
    multiPage,
  };
}

function renderPopover(selection = makeSelection()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const onClose = vi.fn();
  render(
    <QueryClientProvider client={queryClient}>
      <AnnotationPopover
        paperId="paper-1"
        artifactId={ARTIFACT_CURRENT}
        selection={selection}
        onClose={onClose}
      />
    </QueryClientProvider>,
  );
  return { queryClient, onClose };
}

function lastPostBody(): Record<string, unknown> {
  const call = mockApi.POST.mock.calls.at(-1);
  return (call?.[1] as { body?: Record<string, unknown> })?.body ?? {};
}

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [] });
});

describe("AnnotationPopover", () => {
  it("creates a plain highlight with the chosen color and the normalized rects", async () => {
    const { queryClient, onClose } = renderPopover();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("popover-color-blue"));
    await user.click(screen.getByTestId("popover-highlight"));
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    const body = lastPostBody();
    expect(body.artifact_id).toBe(ARTIFACT_CURRENT);
    expect(body.page).toBe(2);
    expect(body.quote).toBe("Some selected text");
    expect(body.color).toBe("blue");
    expect(body.note_md).toBeNull();
    const rects = body.rects as { x0: number; y0: number; x1: number; y1: number }[];
    expect(rects).toHaveLength(1);
    expect(rects[0]!.x0).toBeCloseTo(50 / 612, 6);
    expect(rects[0]!.y0).toBeCloseTo(100 / 792, 6);
    expect(rects[0]!.x1).toBeCloseTo(350 / 612, 6);
    expect(rects[0]!.y1).toBeCloseTo(120 / 792, 6);
    // The popover closes on success and the annotation is in the cache.
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    await waitFor(() => {
      const ids = queryClient
        .getQueryData<PaperAnnotationsResponse>(queryKeys.annotations.paper("paper-1"))
        ?.current?.map((a) => a.id);
      expect(ids?.length).toBe(1);
    });
  });

  it("creates a highlight with a note via 'Add note', with the char counter", async () => {
    const { onClose } = renderPopover();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("popover-add-note"));
    const textarea = screen.getByTestId("popover-note-input");
    expect(screen.getByTestId("popover-note-counter")).toHaveTextContent(`0/${MAX_NOTE_CHARS}`);
    await user.type(textarea, "My **note**");
    expect(screen.getByTestId("popover-note-counter")).toHaveTextContent(`11/${MAX_NOTE_CHARS}`);
    await user.click(screen.getByTestId("popover-save-note"));
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    expect(lastPostBody().note_md).toBe("My **note**");
    expect(lastPostBody().color).toBe("yellow"); // default color
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("saves the note with ⌘Enter (Ctrl+Enter elsewhere)", async () => {
    const { onClose } = renderPopover();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("popover-add-note"));
    await user.type(screen.getByTestId("popover-note-input"), "Quick note");
    await user.keyboard("{Meta>}{Enter}{/Meta}");
    await waitFor(() => expect(mockApi.POST).toHaveBeenCalledTimes(1));
    expect(lastPostBody().note_md).toBe("Quick note");
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("Escape cancels without posting", async () => {
    const { onClose } = renderPopover();
    const user = userEvent.setup();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(mockApi.POST).not.toHaveBeenCalled();
  });

  it("shows the multi-page notice when the selection spans pages", () => {
    renderPopover(makeSelection(true));
    expect(screen.getByTestId("popover-multipage-note")).toHaveTextContent(
      "only the part on page 2 is highlighted",
    );
  });

  it("on error keeps the popover open with the API error and rolls the optimistic insert back", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    installAnnotationsApi({ annotations: [], createFailure: { status: 500, detail: "annotations are full" } });
    const onClose = vi.fn();
    render(
      <QueryClientProvider client={queryClient}>
        <AnnotationPopover
          paperId="paper-1"
          artifactId={ARTIFACT_CURRENT}
          selection={makeSelection()}
          onClose={onClose}
        />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.click(screen.getByTestId("popover-highlight"));
    expect(await screen.findByTestId("popover-error")).toHaveTextContent("annotations are full");
    // Not closed, and the optimistic row was rolled back.
    expect(onClose).not.toHaveBeenCalled();
    expect(
      queryClient.getQueryData<PaperAnnotationsResponse>(queryKeys.annotations.paper("paper-1"))
        ?.current ?? [],
    ).toHaveLength(0);
    expect(mockApi.POST).toHaveBeenCalledTimes(1);
    void fail;
  });
});
