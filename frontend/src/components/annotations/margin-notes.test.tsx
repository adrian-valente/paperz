/**
 * A6 margin notes beside one page: a colour tick for every highlight, a card for every note level
 * with its highlight, cards that collide stacked downward (8 px gap) with a leader to their
 * highlight, a bare highlight's card only while selected, hover tied to the highlight, the
 * note editor (⌘Enter saves), and the cards that do not fit summed up in one line.
 */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import { installAnnotationsApi, makeAnnotation } from "@/components/annotations/annotations-test-utils";
import { MarginNotes, type MarginNotesProps } from "@/components/annotations/margin-notes";
import { mockApi } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

const CARD_HEIGHT = 60;
let restoreHeight: (() => void) | null = null;

beforeAll(() => {
  // jsdom has no layout: every card measures 60 px.
  const descriptor = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "offsetHeight");
  Object.defineProperty(HTMLElement.prototype, "offsetHeight", { configurable: true, get: () => CARD_HEIGHT });
  restoreHeight = () => {
    if (descriptor != null) Object.defineProperty(HTMLElement.prototype, "offsetHeight", descriptor);
  };
});

afterAll(() => restoreHeight?.());

const PAGE = { pageNumber: 1, width: 600, height: 1000, scale: 1, pageGap: 32, gapBelow: 16 };

const NOTE_A = makeAnnotation({ id: "a", rects: [{ x0: 0.1, y0: 0.2, x1: 0.5, y1: 0.22 }], note_md: "First note" });
const NOTE_B = makeAnnotation({ id: "b", rects: [{ x0: 0.1, y0: 0.21, x1: 0.5, y1: 0.23 }], note_md: "Second note", color: "green" });
const BARE = makeAnnotation({ id: "bare", rects: [{ x0: 0.1, y0: 0.6, x1: 0.5, y1: 0.62 }], note_md: null });

function translateY(element: HTMLElement): number {
  return Number(/translateY\((-?[\d.]+)px\)/.exec(element.style.transform)?.[1]);
}

function renderNotes(overrides: Partial<MarginNotesProps> = {}) {
  const props: MarginNotesProps = {
    paperId: "paper-1",
    page: PAGE,
    annotations: [NOTE_A, NOTE_B, BARE],
    selectedId: null,
    flashId: null,
    totalCount: 3,
    showHint: false,
    onSelect: vi.fn(),
    onHover: vi.fn(),
    onOpenList: vi.fn(),
    ...overrides,
  };
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MarginNotes {...props} />
    </QueryClientProvider>,
  );
  return props;
}

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [NOTE_A, NOTE_B, BARE] });
});

describe("MarginNotes", () => {
  it("puts a note's first line level with its highlight and stacks colliding notes 8 px apart", () => {
    renderNotes();
    const first = screen.getByTestId("margin-note-a");
    const second = screen.getByTestId("margin-note-b");
    // The first line's centre (10 px padding + half a 19 px line) on the highlight's centre.
    expect(translateY(first)).toBeCloseTo(210 - 19.5, 5);
    expect(translateY(second)).toBeCloseTo(translateY(first) + CARD_HEIGHT + 8, 5);
    // A tick for every highlight, a card for the notes only.
    expect(screen.getAllByTestId(/^margin-tick-/)).toHaveLength(3);
    expect(screen.queryByTestId("margin-note-bare")).not.toBeInTheDocument();
    // The pushed card is tied to its highlight by an elbow leader; the level one by a hairline.
    const leaders = Array.from(document.querySelectorAll("path"));
    expect(leaders.find((path) => path.dataset.annotationId === "a")?.getAttribute("d")).not.toContain(" V ");
    expect(leaders.find((path) => path.dataset.annotationId === "b")?.getAttribute("d")).toContain(" V ");
  });

  it("shows a bare highlight's card while it is selected, level with it, with Add note", () => {
    renderNotes({ selectedId: "bare" });
    const card = screen.getByTestId("margin-note-bare");
    expect(card).toHaveAttribute("data-selected", "true");
    expect(translateY(card)).toBeCloseTo(610 - 19.5, 5);
    expect(screen.getByTestId("margin-edit-bare")).toHaveTextContent("Add note");
    expect(screen.getByTestId("margin-delete-bare")).toBeInTheDocument();
  });

  it("selects on a click and ties the hover to the highlight", async () => {
    const { onSelect, onHover } = renderNotes();
    const card = screen.getByTestId("margin-note-b");
    fireEvent.mouseEnter(card);
    expect(onHover).toHaveBeenLastCalledWith("b");
    await userEvent.click(card);
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ id: "b" }));
  });

  it("edits a note in place and saves it with ⌘Enter", async () => {
    renderNotes({ selectedId: "a" });
    const user = userEvent.setup();
    await user.click(screen.getByTestId("margin-edit-a"));
    const input = screen.getByTestId("margin-note-input-a");
    await user.clear(input);
    await user.type(input, "Rewritten");
    await user.keyboard("{Meta>}{Enter}{/Meta}");
    await waitFor(() => expect(mockApi.PATCH).toHaveBeenCalledTimes(1));
    expect(mockApi.PATCH).toHaveBeenCalledWith(
      "/api/v1/annotations/{annotation_id}",
      expect.objectContaining({ body: { color: "yellow", note_md: "Rewritten" } }),
    );
  });

  it("sums up the notes that do not fit beside the page and opens the list there", async () => {
    const crowded = Array.from({ length: 6 }, (_, index) =>
      makeAnnotation({ id: `n${index}`, rects: [{ x0: 0.1, y0: 0.05, x1: 0.5, y1: 0.07 }], note_md: `Note ${index}` }),
    );
    const { onOpenList } = renderNotes({ annotations: crowded, page: { ...PAGE, height: 300 }, totalCount: 9 });
    const more = screen.getByTestId("margin-more-1");
    expect(more).toHaveTextContent(/\d more on this page/);
    expect(more).toHaveTextContent("All 9");
    const shown = crowded.filter((annotation) => screen.getByTestId(`margin-note-${annotation.id}`).getAttribute("aria-hidden") !== "true");
    // Nothing placed below the page's band, nothing overlapping.
    const tops = shown.map((annotation) => translateY(screen.getByTestId(`margin-note-${annotation.id}`))).sort((a, b) => a - b);
    tops.forEach((top, index) => {
      if (index > 0) expect(top).toBeGreaterThanOrEqual(tops[index - 1]! + CARD_HEIGHT + 8);
      expect(top + CARD_HEIGHT).toBeLessThanOrEqual(300 + 16);
    });
    await userEvent.click(more);
    expect(onOpenList).toHaveBeenCalledWith(1);
  });

  it("says how to make a note when the PDF has none", () => {
    renderNotes({ annotations: [], showHint: true, totalCount: 0 });
    expect(screen.getByTestId("margin-hint")).toHaveTextContent("Select text on the page to highlight it");
  });
});
