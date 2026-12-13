/**
 * Tests for the reader's annotation sidebar (`annotation-sidebar.tsx`): grouping by page,
 * quote/note/author/time display, click → reveal, permissions (author edits and deletes with a
 * confirm, admin deletes, others read-only), the "On another PDF" group (listed, not
 * scrollable), and the empty state.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { AnnotationSidebar } from "@/components/annotations/annotation-sidebar";
import { groupByPage, type PaperAnnotationsResponse } from "@/components/annotations/use-annotations";
import {
  ARTIFACT_CURRENT,
  ARTIFACT_OTHER,
  installAnnotationsApi,
  makeAnnotation,
} from "@/components/annotations/annotations-test-utils";
import { queryKeys } from "@/lib/query-keys";
import { mockApi } from "@/components/papers/test-mocks";

vi.mock("@/lib/api", async () => {
  const { mockApi } = await import("@/components/papers/test-mocks");
  return { api: mockApi };
});

const OWN = makeAnnotation({
  id: "ann-own",
  page: 2,
  quote: "My own highlight.",
  note_md: "A **note** here.",
  color: "blue",
  can_edit: true,
  can_delete: true,
});
const OTHERS = makeAnnotation({
  id: "ann-other",
  page: 2,
  quote: "Someone else's highlight.",
  author: { id: "u2", name: "Grace" },
  can_edit: false,
  can_delete: false,
  updated_at: "2026-12-04T09:00:00Z",
});
const ADMIN_SEES = makeAnnotation({
  id: "ann-admin",
  page: 1,
  quote: "Another user's, deletable by admin.",
  author: { id: "u3", name: "Linus" },
  can_edit: false,
  can_delete: true,
});
const ON_OLD_PDF = makeAnnotation({
  id: "ann-old",
  artifact_id: ARTIFACT_OTHER,
  page: 5,
  quote: "On a replaced PDF.",
});

function response(overrides: Partial<PaperAnnotationsResponse> = {}): PaperAnnotationsResponse {
  return {
    current_artifact_id: ARTIFACT_CURRENT,
    current: [OTHERS, OWN, ADMIN_SEES],
    other_pdfs: [ON_OLD_PDF],
    ...overrides,
  };
}

function renderSidebar(data = response(), overrides: Partial<Parameters<typeof AnnotationSidebar>[0]> = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  // Prefill the annotations cache so the mutations' cache updates are observable.
  if (data != null) queryClient.setQueryData(queryKeys.annotations.paper("paper-1"), data);
  const onReveal = vi.fn();
  render(
    <QueryClientProvider client={queryClient}>
      <AnnotationSidebar
        paperId="paper-1"
        data={data}
        isLoading={false}
        isError={false}
        selectedId={null}
        flashId={null}
        onReveal={onReveal}
        {...overrides}
      />
    </QueryClientProvider>,
  );
  return { queryClient, onReveal };
}

beforeEach(() => {
  vi.clearAllMocks();
  installAnnotationsApi({ annotations: [OWN, OTHERS, ADMIN_SEES, ON_OLD_PDF] });
});

describe("groupByPage", () => {
  it("groups by page ascending and sorts within a page by the first rect's y", () => {
    const a = makeAnnotation({ id: "a", page: 3, rects: [{ x0: 0, y0: 0.5, x1: 1, y1: 0.6 }] });
    const b = makeAnnotation({ id: "b", page: 1, rects: [{ x0: 0, y0: 0.8, x1: 1, y1: 0.9 }] });
    const c = makeAnnotation({ id: "c", page: 1, rects: [{ x0: 0, y0: 0.1, x1: 1, y1: 0.2 }] });
    expect(groupByPage([a, b, c]).map(([page, items]) => [page, items.map((i) => i.id)])).toEqual([
      [1, ["c", "b"]],
      [3, ["a"]],
    ]);
  });
});

describe("AnnotationSidebar", () => {
  it("groups the current PDF's annotations by page, with quote, note, author and relative time", () => {
    renderSidebar();
    expect(screen.getByTestId("sidebar-page-1")).toBeInTheDocument();
    const page2 = screen.getByTestId("sidebar-page-2");
    expect(within(page2).getByText("My own highlight.")).toBeInTheDocument();
    expect(within(page2).getByText("Someone else's highlight.")).toBeInTheDocument();
    // The note is rendered as Markdown (bold), not raw HTML.
    const own = within(page2).getByTestId("sidebar-annotation-ann-own");
    expect(within(own).getByTestId("annotation-note").querySelector("strong")).toHaveTextContent("note");
    expect(within(own).getByText(/Ada/)).toBeInTheDocument();
    expect(within(page2).getByText(/Grace/)).toBeInTheDocument();
  });

  it("clicking an annotation reveals it (select + scroll + flash, via onReveal)", async () => {
    const { onReveal } = renderSidebar();
    await userEvent.click(screen.getByTestId("sidebar-annotation-button-ann-own"));
    expect(onReveal).toHaveBeenCalledWith(expect.objectContaining({ id: "ann-own", page: 2 }));
  });

  it("the author can edit (color + note) and delete with a confirm; others are read-only", async () => {
    const { queryClient } = renderSidebar();
    const user = userEvent.setup();
    const own = screen.getByTestId("sidebar-annotation-ann-own");
    expect(within(own).getByTestId("sidebar-edit-ann-own")).toBeInTheDocument();
    expect(within(own).getByTestId("sidebar-delete-ann-own")).toBeInTheDocument();
    const others = screen.getByTestId("sidebar-annotation-ann-other");
    expect(within(others).queryByTestId("sidebar-edit-ann-other")).not.toBeInTheDocument();
    expect(within(others).queryByTestId("sidebar-delete-ann-other")).not.toBeInTheDocument();
    // Admin: delete only (can_delete, not can_edit).
    const admin = screen.getByTestId("sidebar-annotation-ann-admin");
    expect(within(admin).queryByTestId("sidebar-edit-ann-admin")).not.toBeInTheDocument();
    expect(within(admin).getByTestId("sidebar-delete-ann-admin")).toBeInTheDocument();

    // Edit: change color and note, save → PATCH with both fields.
    await user.click(within(own).getByTestId("sidebar-edit-ann-own"));
    await user.click(within(own).getByTestId("sidebar-color-ann-own-pink"));
    await user.clear(within(own).getByTestId("sidebar-note-input-ann-own"));
    await user.type(within(own).getByTestId("sidebar-note-input-ann-own"), "updated note");
    await user.click(within(own).getByTestId("sidebar-save-ann-own"));
    await waitFor(() => expect(mockApi.PATCH).toHaveBeenCalledTimes(1));
    expect(mockApi.PATCH).toHaveBeenCalledWith(
      "/api/v1/annotations/{annotation_id}",
      expect.objectContaining({
        params: { path: { annotation_id: "ann-own" } },
        body: { color: "pink", note_md: "updated note" },
      }),
    );
    await waitFor(() =>
      expect(
        queryClient.getQueryData<PaperAnnotationsResponse>(queryKeys.annotations.paper("paper-1"))
          ?.current?.find((a) => a.id === "ann-own")?.color,
      ).toBe("pink"),
    );

    // Delete: confirm, then DELETE; the row leaves the cache.
    await user.click(within(own).getByTestId("sidebar-delete-ann-own"));
    await user.click(within(own).getByTestId("sidebar-confirm-delete-button-ann-own"));
    await waitFor(() => expect(mockApi.DELETE).toHaveBeenCalledTimes(1));
    expect(mockApi.DELETE).toHaveBeenCalledWith(
      "/api/v1/annotations/{annotation_id}",
      expect.objectContaining({ params: { path: { annotation_id: "ann-own" } } }),
    );
    await waitFor(() =>
      expect(
        queryClient.getQueryData<PaperAnnotationsResponse>(queryKeys.annotations.paper("paper-1"))
          ?.current?.map((a) => a.id),
      ).not.toContain("ann-own"),
    );
  });

  it("lists 'On another PDF' annotations with quote + page, without scrolling to them", async () => {
    const { onReveal } = renderSidebar();
    const group = screen.getByTestId("sidebar-other-pdfs");
    expect(within(group).getByText("On a replaced PDF.")).toBeInTheDocument();
    expect(within(group).getByText("p. 5")).toBeInTheDocument();
    await userEvent.click(within(group).getByTestId("sidebar-annotation-button-ann-old"));
    // Reveal is called (selection), but the sidebar itself never scrolls — the orchestrator
    // only scrolls for current-PDF annotations (covered by the reader-level test).
    expect(onReveal).toHaveBeenCalledWith(expect.objectContaining({ id: "ann-old" }));
  });

  it("shows the empty state when there are no annotations", () => {
    renderSidebar(response({ current: [], other_pdfs: [] }));
    expect(screen.getByText(/No annotations yet/)).toBeInTheDocument();
  });

  it("shows a loading skeleton and an error alert", () => {
    renderSidebar(undefined, { isLoading: true });
    expect(screen.getByRole("status", { name: "Loading annotations" })).toBeInTheDocument();
    expect(screen.queryByText(/No annotations yet/)).not.toBeInTheDocument();
    renderSidebar(undefined, { isLoading: false, isError: true, error: new Error("boom") });
    expect(screen.getByText(/Could not load annotations: boom/)).toBeInTheDocument();
  });
});
